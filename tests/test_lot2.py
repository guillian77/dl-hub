"""Tests du lot 2 : parseurs DDL, .crawljob JDownloader, routage et historique.

Deux familles :
- tests hors réseau sur des pages HTML réelles figées dans
  ``tests/fixtures/ddl/`` (aucun accès externe) ;
- tests de vivacité réels, sautés sauf si ``DLHUB_LIVE_TESTS=1``.

Le conteneur dl-hub ne voit pas ``/mnt/user`` : la consommation est simulée
contre un dossier temporaire, jamais contre un vrai JDownloader.
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-import-"), "import.db")
)

from app.clients.jdownloader import (  # noqa: E402
    JDownloaderClient,
    JDownloaderError,
    JDownloaderNotConsumed,
)
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Result, normalize_download_url  # noqa: E402
from app.router import DdlRouter  # noqa: E402
from app.sources.base import BaseSource, SourceRegistry  # noqa: E402
from app.sources.ddl import (  # noqa: E402
    AnnuaireTelechargementSource,
    ExtremeDownSource,
    ZoneTelechargementSource,
)
from app.sources.ddl.base import DdlItem, DdlSource  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "ddl"
LIVE = os.environ.get("DLHUB_LIVE_TESTS") == "1"

SITES = [
    (
        ZoneTelechargementSource,
        "zone_telechargement_search.html",
        "zone_telechargement_detail.html",
        "https://dl-protect.link/",
    ),
    (
        ExtremeDownSource,
        "extreme_down_search.html",
        "extreme_down_detail.html",
        "https://dl-protect.link/",
    ),
    (
        AnnuaireTelechargementSource,
        "annuaire_telechargement_search.html",
        "annuaire_telechargement_detail.html",
        "https://dl-protect.link/",
    ),
]


def _registry(*names: tuple[str, str]) -> SourceRegistry:
    return SourceRegistry(list(names) or [(cls.name, "ddl") for cls, *_ in SITES])


# ---------------------------------------------------------------------------
# Parseurs (fixtures HTML réelles)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_cls,search_file,detail_file,host_prefix", SITES)
def test_parse_search_extrait_titre_url_qualite(
    source_cls: type, search_file: str, detail_file: str, host_prefix: str
) -> None:
    source = source_cls(_registry(), configured=True)
    items = source.parse_search((FIXTURES / search_file).read_text(encoding="utf-8"))

    assert len(items) >= 5
    first = items[0]
    assert first.title
    assert first.page_url.startswith(source.base_url)
    assert "?p=film&id=" in first.page_url
    assert first.quality in {"dvdrip", "hdlight", "bluray", "web-dl", "webrip", "bdrip"}


@pytest.mark.parametrize("source_cls,search_file,detail_file,host_prefix", SITES)
def test_parse_detail_extrait_lien_taille_langue(
    source_cls: type, search_file: str, detail_file: str, host_prefix: str
) -> None:
    source = source_cls(_registry(), configured=True)
    html = (FIXTURES / detail_file).read_text(encoding="utf-8")
    detail = source.parse_detail(html, f"{source.base_url}/?p=film&id=1-test")

    assert detail["download_url"].startswith(host_prefix)
    assert "rqts-url" not in detail["download_url"]
    assert detail["size"] and detail["size"] > 0
    assert detail["language"] == "fr"
    assert detail["quality"]


def test_parseur_sur_page_invalide_ne_leve_pas() -> None:
    source = ZoneTelechargementSource(_registry(), configured=True)
    assert source.parse_search((FIXTURES / "broken.html").read_text()) == []


def test_source_cassee_isolee_et_visible_dans_sources(monkeypatch) -> None:
    class GoodDdl(BaseSource):
        name = "good_ddl"
        kind = "ddl"

        def __init__(self, registry: SourceRegistry, *, configured: bool = True) -> None:
            super().__init__(registry)
            registry.get(self.name).configured = configured

        def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
            return [
                Result(
                    title=f"{query} ddl",
                    source=self.name,
                    kind="ddl",
                    url="https://example.test/film/1",
                )
            ]

    class BrokenDdl(GoodDdl):
        name = "broken_ddl"

        def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
            raise RuntimeError("HTML inattendu")

    import app.main as main_module

    monkeypatch.setattr(main_module, "DDL_SOURCES", (GoodDdl, BrokenDdl))
    settings = replace(
        Settings.from_env(),
        db_path=":memory:",
        ddl_enabled=True,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
        jd_watch_dir="",
    )
    client = TestClient(create_app(settings))
    response = client.post("/search", json={"query": "matrix"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["results"][0]["source"] == "good_ddl"
    assert payload["sources"]["broken_ddl"]["status"] == "error"
    assert "HTML inattendu" in payload["sources"]["broken_ddl"]["last_error"]


# ---------------------------------------------------------------------------
# Générateur .crawljob
# ---------------------------------------------------------------------------


def test_crawljob_contenu_et_nom_unique(tmp_path: Path) -> None:
    client = JDownloaderClient(str(tmp_path))
    url = "https://dl-protect.link/abc?fn=ZmlsbQ%3D%3D"
    first = client.enqueue(url, package_name="Matrix", comment="dl-hub abc123")
    second = client.enqueue(url, package_name="Matrix", comment="dl-hub abc123")

    assert first != second
    assert first.suffix == ".crawljob"
    body = first.read_text(encoding="utf-8")
    assert f"text={url}\n" in body
    assert "packageName=Matrix\n" in body
    assert "autoStart=TRUE\n" in body
    assert "comment=dl-hub abc123\n" in body
    assert [line.split("=", 1)[0] for line in body.strip().splitlines()] == [
        "text",
        "packageName",
        "autoStart",
        "comment",
    ]


def test_crawljob_dossier_absent_refuse_explicitement(tmp_path: Path) -> None:
    client = JDownloaderClient(str(tmp_path / "absent"))
    with pytest.raises(JDownloaderError, match="introuvable"):
        client.enqueue("https://example.test/a", package_name="x", comment="y")


def test_crawljob_dossier_vide_desactive(tmp_path: Path) -> None:
    client = JDownloaderClient("")
    with pytest.raises(JDownloaderError, match="JD_WATCH_DIR vide"):
        client.enqueue("https://example.test/a", package_name="x", comment="y")


def test_crawljob_consomme_puis_disparait(tmp_path: Path) -> None:
    client = JDownloaderClient(str(tmp_path), consume_timeout=2.0)
    router = DdlRouter(client, consume_timeout=2.0)

    stop = threading.Event()

    def consumer() -> None:
        while not stop.is_set():
            for path in tmp_path.glob("*.crawljob"):
                path.unlink()
            time.sleep(0.02)

    thread = threading.Thread(target=consumer, daemon=True)
    thread.start()
    try:
        routed = router.grab(
            "https://example.test/film/1", package_name="Film", comment="dl-hub test"
        )
    finally:
        stop.set()
        thread.join(timeout=1)

    assert routed["target"] == "jdownloader"
    assert not Path(routed["path"]).exists()


def test_crawljob_non_consomme_leve_et_conserve_le_fichier(tmp_path: Path) -> None:
    client = JDownloaderClient(str(tmp_path), consume_timeout=0.2)
    router = DdlRouter(client, consume_timeout=0.2)
    with pytest.raises(JDownloaderNotConsumed, match="toujours présent"):
        router.grab("https://example.test/film/1", package_name="Film", comment="x")
    assert list(tmp_path.glob("*.crawljob"))


# ---------------------------------------------------------------------------
# Routage /grab et anti-doublon
# ---------------------------------------------------------------------------


def _app_with_jd(tmp_path: Path, *, consume: bool, timeout: float = 1.0):
    settings = replace(
        Settings.from_env(),
        db_path=str(tmp_path / "history.db"),
        ddl_enabled=False,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
        jd_watch_dir=str(tmp_path),
        jd_consume_timeout=timeout,
    )
    return TestClient(create_app(settings))


def _start_consumer(directory: Path, captured: list[str]) -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()

    def run() -> None:
        while not stop.is_set():
            for path in directory.glob("*.crawljob"):
                try:
                    captured.append(path.read_text(encoding="utf-8"))
                    path.unlink()
                except FileNotFoundError:
                    pass
            time.sleep(0.02)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return stop, thread


def test_grab_url_ddl_ecrit_un_crawljob(tmp_path: Path) -> None:
    captured: list[str] = []
    stop, thread = _start_consumer(tmp_path, captured)
    try:
        client = _app_with_jd(tmp_path, consume=True)
        response = client.post(
            "/grab", json={"url": "https://dl-protect.link/abc?fn=ZmlsbQ%3D%3D"}
        )
    finally:
        stop.set()
        thread.join(timeout=1)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "added"
    assert payload["kind"] == "ddl"
    assert payload["target"] == "jdownloader"
    assert payload["path"].endswith(".crawljob")
    assert len(captured) == 1
    assert "text=https://dl-protect.link/abc?fn=ZmlsbQ%3D%3D" in captured[0]


def test_grab_url_ddl_doublon_normalise(tmp_path: Path) -> None:
    captured: list[str] = []
    stop, thread = _start_consumer(tmp_path, captured)
    try:
        client = _app_with_jd(tmp_path, consume=True)
        first = client.post(
            "/grab",
            json={"url": "https://DL-Protect.link/abc?fn=ZmlsbQ%3D%3D&utm_source=x"},
        )
        second = client.post(
            "/grab",
            json={"url": "https://dl-protect.link/abc?fn=ZmlsbQ%3D%3D#fragment"},
        )
    finally:
        stop.set()
        thread.join(timeout=1)

    assert first.json()["status"] == "added"
    assert second.json()["status"] == "duplicate"
    assert second.json()["added_at"] == first.json()["added_at"]
    assert len(captured) == 1


def test_grab_ddl_non_consomme_marque_failed(tmp_path: Path) -> None:
    client = _app_with_jd(tmp_path, consume=False, timeout=0.2)
    response = client.post("/grab", json={"url": "https://example.test/film/42"})

    assert response.status_code == 502
    assert "JDownloader" in response.json()["detail"]
    history = client.get("/history").json()["downloads"]
    assert len(history) == 1
    assert history[0]["kind"] == "ddl"
    assert history[0]["target"] == "jdownloader"
    assert history[0]["status"] == "failed"
    assert list(tmp_path.glob("*.crawljob")), "le fichier non consommé doit rester visible"


def test_grab_sans_url_ni_result_id_refuse(tmp_path: Path) -> None:
    client = _app_with_jd(tmp_path, consume=True)
    assert client.post("/grab", json={}).status_code == 400


def test_grab_resultat_ddl_recherche(tmp_path: Path, monkeypatch) -> None:
    class DdlStub(BaseSource):
        name = "ddl_stub"
        kind = "ddl"

        def __init__(self, registry: SourceRegistry, *, configured: bool = True) -> None:
            super().__init__(registry)
            registry.get(self.name).configured = configured

        def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
            return [
                Result(
                    title="Matrix",
                    source=self.name,
                    kind="ddl",
                    url="https://example.test/matrix",
                )
            ]

    import app.main as main_module

    monkeypatch.setattr(main_module, "DDL_SOURCES", (DdlStub,))
    captured: list[str] = []
    stop, thread = _start_consumer(tmp_path, captured)
    try:
        settings = replace(
            Settings.from_env(),
            db_path=str(tmp_path / "history.db"),
            ddl_enabled=True,
            cpasbien_enabled=False,
            oxtorrent_enabled=False,
            jd_watch_dir=str(tmp_path),
            jd_consume_timeout=1.0,
        )
        client = TestClient(create_app(settings))
        search = client.post("/search", json={"query": "matrix"})
        result_id = search.json()["results"][0]["result_id"]
        response = client.post("/grab", json={"result_id": result_id})
    finally:
        stop.set()
        thread.join(timeout=1)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "added"
    assert "packageName=Matrix" in captured[0]


def test_historique_distingue_torrent_et_ddl(tmp_path: Path) -> None:
    captured: list[str] = []
    stop, thread = _start_consumer(tmp_path, captured)
    try:
        client = _app_with_jd(tmp_path, consume=True)
        client.post("/grab", json={"url": "https://example.test/film/1"})
        client.app.state.history.record(
            hash="hash:abc",
            title="Andor S01",
            source="prowlarr",
            kind="torrent",
            target="qbittorrent",
            status="added",
        )
        history = client.get("/history").json()["downloads"]
    finally:
        stop.set()
        thread.join(timeout=1)

    kinds = {(row["kind"], row["target"]) for row in history}
    assert ("ddl", "jdownloader") in kinds
    assert ("torrent", "qbittorrent") in kinds


def test_dedupe_ddl_ne_fusionne_pas_deux_sites_sur_le_titre() -> None:
    from app.main import _dedupe

    first = Result(
        title="Matrix",
        source="zone_telechargement",
        kind="ddl",
        url="https://dl-protect.link/aaa?fn=1",
        page_url="https://www.zone-telechargement.design/?p=film&id=3254-matrix",
    )
    second = Result(
        title="Matrix",
        source="extreme_down",
        kind="ddl",
        url="https://dl-protect.link/bbb?fn=2",
        page_url="https://www.extreme-down.design/?p=film&id=2903-avatar",
    )
    assert len(_dedupe([first, second])) == 2

    same = Result(
        title="Matrix",
        source="annuaire_telechargement",
        kind="ddl",
        url="https://dl-protect.link/aaa?fn=1",
        page_url="https://www.zone-telechargement.design/?p=film&id=3254-matrix",
    )
    assert len(_dedupe([first, same])) == 1


def test_normalize_download_url_conserve_la_fiche_et_retire_le_tracage() -> None:
    assert normalize_download_url(
        "HTTPS://WWW.Zone-Telechargement.Design/?p=film&id=42&utm_source=x#top"
    ) == "https://www.zone-telechargement.design/?id=42&p=film"
    assert normalize_download_url("https://a.test/x?b=2&a=1") == "https://a.test/x?a=1&b=2"


# ---------------------------------------------------------------------------
# #17 : un résultat sans lien de téléchargement réel n'est pas grabable
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeHttp:
    def get(self, url: str, params: Any = None) -> _FakeResponse:  # noqa: ARG002
        return _FakeResponse("<html>stub</html>")


class _PageOnlyDdl(DdlSource):
    """Deux fiches, une seule enrichie : la seconde n'a pas de lien direct."""

    name = "ddl_pages"
    kind = "ddl"
    base_url = "https://www.zone-telechargement.design"
    detail_limit = 1

    def __init__(self, registry: SourceRegistry, *, configured: bool = True) -> None:
        super().__init__(registry, client=_FakeHttp(), configured=configured)  # type: ignore[arg-type]

    def parse_search(self, html: str) -> list[DdlItem]:  # noqa: ARG002
        return [
            DdlItem(
                title="Matrix",
                page_url="https://www.zone-telechargement.design/?p=film&id=1-matrix",
            ),
            DdlItem(
                title="Armitage III Dual-Matrix",
                page_url="https://www.zone-telechargement.design/?p=film&id=20969-armitage-iii",
            ),
        ]

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:  # noqa: ARG002
        if page_url.endswith("id=1-matrix"):
            return {"download_url": "https://dl-protect.link/aaa?fn=1"}
        return {}


def test_resultat_ddl_sans_lien_reel_refuse_au_grab(tmp_path: Path, monkeypatch) -> None:
    import app.main as main_module

    monkeypatch.setattr(main_module, "DDL_SOURCES", (_PageOnlyDdl,))
    settings = replace(
        Settings.from_env(),
        db_path=str(tmp_path / "history.db"),
        ddl_enabled=True,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
        jd_watch_dir=str(tmp_path),
        jd_consume_timeout=1.0,
    )
    client = TestClient(create_app(settings))

    search = client.post("/search", json={"query": "matrix", "kind": "ddl"})
    assert search.status_code == 200, search.text
    results = {row["title"]: row for row in search.json()["results"]}
    # La fiche enrichie porte le vrai lien ; l'autre ne le fabrique pas.
    assert results["Matrix"]["url"].startswith("https://dl-protect.link/")
    result = results["Armitage III Dual-Matrix"]
    assert result["page_url"]
    assert result["url"] == "", "la page du site ne doit jamais tenir lieu de lien"
    assert result["url"] != result["page_url"]

    response = client.post("/grab", json={"result_id": result["result_id"]})
    assert response.status_code == 422, response.text
    assert "téléchargement" in response.json()["detail"].lower()
    assert list(tmp_path.glob("*.crawljob")) == []
    assert client.get("/history").json()["downloads"] == []


def test_grab_url_de_page_ddl_refuse_sans_fichier(tmp_path: Path) -> None:
    client = _app_with_jd(tmp_path, consume=True)
    response = client.post(
        "/grab",
        json={"url": "https://www.zone-telechargement.design/?p=film&id=20969-armitage-iii"},
    )
    assert response.status_code == 422, response.text
    assert "téléchargement" in response.json()["detail"].lower()
    assert list(tmp_path.glob("*.crawljob")) == []
    assert client.get("/history").json()["downloads"] == []


# ---------------------------------------------------------------------------
# #18 : un échec n'est pas un doublon, le retry doit repartir
# ---------------------------------------------------------------------------


def test_grab_ddl_echec_puis_retry_reussi(tmp_path: Path) -> None:
    client = _app_with_jd(tmp_path, consume=False, timeout=0.2)
    url = "https://dl-protect.link/retry?fn=x"

    first = client.post("/grab", json={"url": url})
    assert first.status_code == 502, first.text
    assert client.get("/history").json()["downloads"][0]["status"] == "failed"
    # Le fichier non consommé reste dans le dossier : on le retire avant le retry.
    for path in tmp_path.glob("*.crawljob"):
        path.unlink()

    captured: list[str] = []
    stop, thread = _start_consumer(tmp_path, captured)
    try:
        second = client.post("/grab", json={"url": url})
    finally:
        stop.set()
        thread.join(timeout=1)

    assert second.status_code == 200, second.text
    assert second.json()["status"] == "added", second.text
    assert len(captured) == 1
    assert f"text={url}" in captured[0]
    statuses = [row["status"] for row in client.get("/history").json()["downloads"]]
    assert statuses == ["added"]


# ---------------------------------------------------------------------------
# #19 : le .crawljob doit être lisible par JDownloader sous un autre UID
# ---------------------------------------------------------------------------


def test_crawljob_permissions_lisibles_malgre_umask(tmp_path: Path) -> None:
    previous = os.umask(0)
    try:
        path = JDownloaderClient(str(tmp_path)).enqueue(
            "https://dl-protect.link/a", package_name="x", comment="y"
        )
    finally:
        os.umask(previous)

    mode = path.stat().st_mode & 0o777
    assert mode == 0o644, oct(mode)
    assert mode & 0o044 == 0o044  # lecture groupe et autres


# ---------------------------------------------------------------------------
# #20 : l'écriture atomique elle-même doit être testée
# ---------------------------------------------------------------------------


def test_crawljob_ecriture_non_atomique_ne_laisse_aucun_fichier(tmp_path: Path, monkeypatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("panne simulée pendant le rename")

    # Si l'implémentation écrit directement dans le fichier final, os.replace
    # n'est jamais appelé : enqueue réussit et le test échoue sur l'assertion.
    monkeypatch.setattr("app.clients.jdownloader.os.replace", boom)

    with pytest.raises(OSError, match="panne simulée"):
        JDownloaderClient(str(tmp_path)).enqueue(
            "https://dl-protect.link/a", package_name="x", comment="y"
        )

    assert list(tmp_path.glob("*.crawljob")) == [], "un fichier final partiel est apparu"
    assert list(tmp_path.iterdir()) == [], "un temporaire est resté dans le dossier"


# ---------------------------------------------------------------------------
# Vivacité réelle (réseau requis)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not LIVE, reason="DLHUB_LIVE_TESTS=1 requis (accès réseau réel)")
@pytest.mark.parametrize("source_cls,search_file,detail_file,host_prefix", SITES)
def test_live_recherche_reelle(
    source_cls: type, search_file: str, detail_file: str, host_prefix: str
) -> None:
    source = source_cls(_registry(), configured=True)
    try:
        results = source.search("matrix")
    finally:
        source.close()

    assert results, f"{source.name} ne renvoie aucun résultat réel"
    assert all(result.kind == "ddl" for result in results)
    assert all(result.title and (result.url or result.page_url) for result in results)
    # ``url`` est soit un vrai lien direct, soit vide : jamais la page déguisée.
    assert all(result.url == "" or result.url.startswith("http") for result in results)
    assert all(not result.page_url or result.url != result.page_url for result in results)
