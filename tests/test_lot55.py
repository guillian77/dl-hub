"""Lot 2 / #55 : sources DDL Wawacity et Zone-Annuaire.

Deux familles, comme les autres lots DDL :

- hors réseau, sur des pages réelles figées dans ``tests/fixtures/ddl/`` :
  recherche films, recherche séries, fiche film et fiche série ;
- vivacité réelle, sautée sauf si ``DLHUB_LIVE_TESTS=1``.

Le test discriminant ``test_detail_ne_renvoie_jamais_la_fiche`` échoue si un
parseur retourne l'URL de la page au lieu du lien de téléchargement.
"""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-b55-"), "import.db")
)

from app.clients.jdownloader import JDownloaderClient  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.router import DdlRouter  # noqa: E402
from app.sources.base import SourceRegistry  # noqa: E402
from app.sources.ddl import (  # noqa: E402
    DDL_SOURCES,
    WawacitySource,
    ZoneAnnuaireSource,
)
from app.sources.ddl.base import is_ddl_page_url  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "ddl"
LIVE = os.environ.get("DLHUB_LIVE_TESTS") == "1"

SITES = [
    (WawacitySource, "wawacity"),
    (ZoneAnnuaireSource, "zone_annuaire"),
]


def _registry(cls: type) -> SourceRegistry:
    return SourceRegistry([(cls.name, "ddl")])


def _fixture(prefix: str, suffix: str) -> str:
    return (FIXTURES / f"{prefix}_{suffix}.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Recherche : films et séries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_recherche_films_remonte_des_fiches(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))

    assert len(items) >= 5, f"{source.name} ne parse aucun film"
    assert all("?p=film&id=" in item.page_url for item in items)
    assert all(item.title for item in items)
    # Aucun lien de téléchargement dans la page de recherche : la fiche reste
    # la seule adresse connue tant que l'enrichissement n'a pas eu lieu.
    assert any(item.download_url is None for item in items)


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_recherche_series_remonte_saison_et_version(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "series_search"))

    assert len(items) >= 5, f"{source.name} ne parse aucune série"
    assert all("?p=serie&id=" in item.page_url for item in items)
    dexter = [item for item in items if "dexter" in item.title.lower()]
    assert dexter, f"{source.name} perd le titre des saisons"
    assert any("saison 1" in item.title.lower() for item in dexter)
    assert all(item.language == "fr" for item in dexter)


def test_recherche_sans_correspondance_ne_rend_pas_les_derniers_ajouts() -> None:
    """Wawacity/ZA servent les derniers ajouts quand rien ne correspond.

    La fixture est la page réelle ``?p=films&search=dexter`` : aucun film ne
    s'appelle Dexter, la page liste pourtant dix films récents (dont
    ``Rocketman``, réalisé par Dexter Fletcher). Le filtre par titre doit
    rendre une liste vide au lieu de ces faux positifs.
    """
    source = WawacitySource(_registry(WawacitySource), configured=True)
    page = (FIXTURES / "wawacity_search_sans_resultat.html").read_text(encoding="utf-8")

    assert len(source.parse_search(page)) >= 5, "la page de repli doit être parsable"
    assert source.refine_items(source.parse_search(page), "dexter") == []


# ---------------------------------------------------------------------------
# Fiche : vrai lien de téléchargement, taille, langue, qualité
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_detail_film_extrait_lien_taille_langue(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))
    detail = source.parse_detail(_fixture(prefix, "detail"), items[0].page_url)

    assert detail["download_url"].startswith("https://dl-protect.link/")
    assert "rqts-url" not in detail["download_url"]
    assert detail["size"] == 700 * 1024 * 1024
    assert detail["language"] == "fr"
    assert detail["quality"] == "dvdrip"


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_detail_serie_extrait_un_vrai_lien(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "series_search"))
    detail = source.parse_detail(_fixture(prefix, "series_detail"), items[0].page_url)

    assert detail["download_url"].startswith("https://dl-protect.link/")
    assert "rqts-url" not in detail["download_url"]
    assert detail["language"] == "fr"


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_detail_ne_renvoie_jamais_la_fiche(source_cls: type, prefix: str) -> None:
    """Discriminant : un parseur qui rend la page au lieu du lien échoue ici."""
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))
    page_url = items[0].page_url
    detail = source.parse_detail(_fixture(prefix, "detail"), page_url)

    assert detail["download_url"] != page_url
    assert not is_ddl_page_url(detail["download_url"])


# ---------------------------------------------------------------------------
# Enrichissement, grab et visibilité dans /sources
# ---------------------------------------------------------------------------


class _PagesHttp:
    """Double HTTP minimal : pages réelles figées, aucun réseau."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def get(self, url: str, params: Optional[dict[str, str]] = None):
        class _Response:
            def __init__(self, text: str) -> None:
                self.text = text

            def raise_for_status(self) -> None:
                return None

        suffix = "search" if params and params.get("p") == "films" else "series_search"
        if params is None:
            suffix = "detail"
        return _Response(_fixture(self.prefix, suffix))


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_resultats_enrichis_portent_le_lien_pas_la_fiche(
    source_cls: type, prefix: str
) -> None:
    source = source_cls(
        _registry(source_cls),
        client=_PagesHttp(prefix),  # type: ignore[arg-type]
        configured=True,
        detail_limit=2,
    )
    results = source.search("matrix")

    assert results, f"{source.name} ne remonte rien"
    # ``detail_limit=2`` : seuls les deux premiers résultats sont enrichis.
    for result in results[:2]:
        assert result.url.startswith("https://dl-protect.link/"), result.title
        assert result.url != result.page_url
        assert not is_ddl_page_url(result.url)
    assert any(not result.url for result in results[2:]), (
        "une fiche non enrichie doit rester non grabable (url vide)"
    )


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_grab_ecrit_un_crawljob_avec_le_lien_reel(
    source_cls: type, prefix: str, tmp_path: Path
) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))
    detail = source.parse_detail(_fixture(prefix, "detail"), items[0].page_url)
    link = detail["download_url"]

    client = JDownloaderClient(str(tmp_path))
    router = DdlRouter(client, consume_timeout=2.0)
    captured: list[tuple[Path, str]] = []

    stop = threading.Event()

    def consumer() -> None:
        while not stop.is_set():
            for path in tmp_path.glob("*.crawljob"):
                try:
                    captured.append((path, path.read_text(encoding="utf-8")))
                    path.unlink()
                except FileNotFoundError:
                    pass
            threading.Event().wait(0.02)

    thread = threading.Thread(target=consumer, daemon=True)
    thread.start()
    try:
        routed = router.grab(link, package_name=items[0].title, comment="dl-hub b55")
    finally:
        stop.set()
        thread.join(timeout=1)

    assert routed["target"] == "jdownloader"
    assert len(captured) == 1
    body = captured[0][1]
    assert f"text={link}\n" in body
    assert f"packageName={items[0].title}\n" in body
    # Jamais la fiche dans le .crawljob.
    assert "?p=film&id=" not in body


def test_les_deux_sources_sont_visibles_dans_sources() -> None:
    assert WawacitySource in DDL_SOURCES
    assert ZoneAnnuaireSource in DDL_SOURCES

    settings = replace(
        Settings.from_env(),
        db_path=":memory:",
        ddl_enabled=True,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
        jd_watch_dir="",
    )
    client = TestClient(create_app(settings))
    payload = client.get("/api/sources").json()
    names = {source["name"] for source in payload["sources"]}

    assert {"wawacity", "zone_annuaire"} <= names


# ---------------------------------------------------------------------------
# Vivacité réelle (sautée sans réseau)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not LIVE, reason="DLHUB_LIVE_TESTS=1 requis (réseau réel)")
@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_live_recherche_films_et_series(source_cls: type, prefix: str) -> None:
    source = source_cls(SourceRegistry([(source_cls.name, "ddl")]), configured=True)
    try:
        for section in source.search_sections:
            query = "dexter" if section["p"] == "series" else "matrix"
            params = {key: value.format(query=query) for key, value in section.items()}
            response = source._get(source.search_path, params=params, timeout=20)
            items = source.parse_search(response.text)
            assert items, f"{source.name} {section['p']}: aucun résultat réel"
            detail = source.parse_detail(
                source._get(items[0].page_url, timeout=20).text, items[0].page_url
            )
            assert detail["download_url"], f"{source.name}: fiche sans lien réel"
            assert not is_ddl_page_url(detail["download_url"])
    finally:
        source.close()
