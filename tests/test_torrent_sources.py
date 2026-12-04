"""Tests des deux sources torrent scrapées : cpasbien et oxtorrent.

Aucun accès réseau : les pages de recherche et de fiche sont des captures
réelles figées dans ``tests/fixtures/cpasbien/`` et
``tests/fixtures/oxtorrent/``, servies par ``httpx.MockTransport``.

Les assertions sont discriminantes par construction : seeds et leechs ont des
valeurs différentes, tout comme taille et nombre de résultats, ce qui fait
échouer un parseur qui inverse deux champs.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-import-"), "import.db")
)

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.sources.base import STATUS_ERROR, SourceRegistry  # noqa: E402
from app.sources.cpasbien import CATEGORIES as CPASBIEN_CATEGORIES  # noqa: E402
from app.sources.cpasbien import CpasbienSource  # noqa: E402
from app.sources.oxtorrent import CATEGORIES as OXTORRENT_CATEGORIES  # noqa: E402
from app.sources.oxtorrent import OxtorrentSource  # noqa: E402
from app.sources.torrent_base import RateLimited, build_magnet, parse_size  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(site: str, name: str) -> str:
    return (FIXTURES / site / f"{name}.html").read_text(encoding="utf-8")


CPAS_SEARCH = fixture_text("cpasbien", "search")
CPAS_DETAIL = fixture_text("cpasbien", "detail")
OX_SEARCH = fixture_text("oxtorrent", "search")
OX_DETAIL = fixture_text("oxtorrent", "detail")

CPAS_HASH = "01d1c721643a3df8e36ee5abd7a055604fa91d37"
OX_HASH_HEX = "1f0dc00bc16a7fc50918f3d2e4622660ca3ed133"
OX_HASH_BASE32 = "D4G4AC6BNJ74KCIY6PJOIYRGMDFD5UJT"


# ---------------------------------------------------------------------------
# Doubles HTTP
# ---------------------------------------------------------------------------


def transport(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def cpas_client(search_html: str = CPAS_SEARCH, detail_html: str = CPAS_DETAIL):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, text=search_html)
        if "/detail/" in request.url.path:
            return httpx.Response(200, text=detail_html)
        return httpx.Response(404)

    return transport(handler)


def ox_client(search_html: str = OX_SEARCH, detail_html: str = OX_DETAIL):
    def handler(request: httpx.Request) -> httpx.Response:
        if "/torrent/" in request.url.path:
            return httpx.Response(200, text=detail_html)
        return httpx.Response(200, text=search_html)

    return transport(handler)


def make_source(source_cls, client: httpx.Client):
    registry = SourceRegistry([(source_cls.name, "torrent")])
    return source_cls(
        registry, client=client, configured=True, min_interval=0, detail_limit=6
    )


# ---------------------------------------------------------------------------
# cpasbien : analyse de la page de recherche
# ---------------------------------------------------------------------------


def test_cpasbien_parse_search_titre_taille_seeds_leechs() -> None:
    source = make_source(CpasbienSource, cpas_client())
    items = source.parse_search(CPAS_SEARCH)

    assert len(items) == 32
    assert items[2] == {
        "title": "Stranger.Things.S05.MULTi.VF2.HDR.DV.2160p.WEB.H265-FW",
        "page_url": "https://www.cpasbien.ws/detail/79988",
        "size": 100051263160,  # 93.18 GB
        "seeders": 50,
        "leechers": 46,
    }


def test_cpasbien_seeds_et_leechs_ne_sont_pas_inverses() -> None:
    """Un parseur qui échange ``seed_ok`` et ``seed_nok`` doit échouer ici."""
    source = make_source(CpasbienSource, cpas_client())
    items = source.parse_search(CPAS_SEARCH)

    seeders = sum(item["seeders"] or 0 for item in items)
    leechers = sum(item["leechers"] or 0 for item in items)
    assert (items[2]["seeders"], items[2]["leechers"]) == (50, 46)
    assert (items[0]["seeders"], items[0]["leechers"]) == (44, 20)
    assert seeders != leechers
    assert seeders > leechers


def test_cpasbien_taille_lue_dans_poid_et_pas_dans_seeds() -> None:
    source = make_source(CpasbienSource, cpas_client())
    items = source.parse_search(CPAS_SEARCH)

    assert items[0]["size"] == 9717363507  # 9.05 GB
    assert items[1]["size"] == 14302241095  # 13.32 GB
    assert items[0]["size"] != items[0]["seeders"]


# ---------------------------------------------------------------------------
# cpasbien : fiche, info-hash et aimant
# ---------------------------------------------------------------------------


def test_cpasbien_parse_detail_infohash_et_compteurs() -> None:
    source = make_source(CpasbienSource, cpas_client())
    detail = source.parse_detail(CPAS_DETAIL, "https://www.cpasbien.ws/detail/79988")

    assert detail["title"] == "Stranger Things Saison 5 MULTI HDTV 2160p x265 2025"
    assert detail["info_hash"] == CPAS_HASH
    assert detail["size"] == 100051263160
    assert detail["seeders"] == 50
    assert detail["leechers"] == 46
    assert "01d1c721643a3df8e36ee5abd7a055604fa91d37" in detail["magnet"]


def test_cpasbien_aimant_construit_avec_le_nom_du_resultat() -> None:
    expected = (
        "magnet:?xt=urn:btih:01d1c721643a3df8e36ee5abd7a055604fa91d37"
        "&dn=Stranger.Things.S05.MULTi.VF2.HDR.DV.2160p.WEB.H265-FW"
    )
    assert build_magnet(CPAS_HASH, "Stranger.Things.S05.MULTi.VF2.HDR.DV.2160p.WEB.H265-FW") == expected


def test_cpasbien_recherche_complete_normalisee() -> None:
    source = make_source(CpasbienSource, cpas_client())
    results = source.search("stranger things")

    assert len(results) == 6
    first = results[2]
    assert first.source == "cpasbien"
    assert first.kind == "torrent"
    assert first.seeders == 50 and first.leechers == 46
    assert first.size == 100051263160
    assert first.info_hash == CPAS_HASH
    assert first.magnet == build_magnet(CPAS_HASH, first.title)
    assert first.url == first.magnet
    assert first.page_url == "https://www.cpasbien.ws/detail/79988"


def test_cpasbien_recherche_post_formulaire_sur_la_racine() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=CPAS_SEARCH)

    source = make_source(CpasbienSource, transport(handler))
    source.search_request("stranger things", {})

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert request.url.host == "www.cpasbien.ws"
    assert request.url.path == "/"
    assert request.content.decode() == "torrentSearch=stranger+things"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"


@pytest.mark.parametrize("category", CPASBIEN_CATEGORIES)
def test_cpasbien_chemin_de_categorie(category: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=CPAS_SEARCH)

    source = make_source(CpasbienSource, transport(handler))
    source.search_request("dune", {"category": category})

    assert seen[0].method == "GET"
    assert seen[0].url.path == f"/recherche/{category}/dune"
    assert seen[0].content == b""


def test_cpasbien_categorie_inconnue_reste_sur_la_racine() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=CPAS_SEARCH)

    source = make_source(CpasbienSource, transport(handler))
    source.search_request("dune", {"category": "../../admin"})

    assert seen[0].method == "POST"
    assert seen[0].url.path == "/"
    assert seen[0].content.decode() == "torrentSearch=dune"


# ---------------------------------------------------------------------------
# oxtorrent : recherche, chemin, fiche
# ---------------------------------------------------------------------------


def test_oxtorrent_parse_search_libelle_taille_seeds_leechs() -> None:
    source = make_source(OxtorrentSource, ox_client())
    items = source.parse_search(OX_SEARCH)

    assert len(items) == 50
    assert items[0] == {
        "title": "Stranger Things S03E07 FRENCH HDTV",
        "page_url": "https://www.oxtorrent.co/torrent/60414/stranger-things-s03e07-french-hdtv",
        "size": 472698060,  # 450.8 MB
        "seeders": 642,
        "leechers": 202,
    }


def test_oxtorrent_seeds_taille_et_leechs_distincts() -> None:
    source = make_source(OxtorrentSource, ox_client())
    items = source.parse_search(OX_SEARCH)

    assert (items[0]["size"], items[0]["seeders"], items[0]["leechers"]) == (
        472698060,
        642,
        202,
    )
    assert items[1]["size"] == 564763033  # 538.6 MB
    # Une inversion seeds/leechs ou taille/seeds casse ces trois égalités.
    assert len({items[0]["size"], items[0]["seeders"], items[0]["leechers"]}) == 3


def test_oxtorrent_parse_detail_aimant_et_infohash_normalise() -> None:
    source = make_source(OxtorrentSource, ox_client())
    detail = source.parse_detail(
        OX_DETAIL,
        "https://www.oxtorrent.co/torrent/60414/stranger-things-s03e07-french-hdtv",
    )

    assert detail["title"] == "Stranger Things S03E07 FRENCH HDTV"
    assert detail["info_hash"] == OX_HASH_HEX
    assert detail["size"] == 472698060
    assert detail["seeders"] == 642
    assert detail["leechers"] == 202
    assert OX_HASH_BASE32 in detail["magnet"]
    assert detail["magnet"].startswith("magnet:?xt=urn:btih:")


def test_oxtorrent_recherche_get_avec_plus() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=OX_SEARCH)

    source = make_source(OxtorrentSource, transport(handler))
    source.search_request("stranger things", {})

    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/recherche/stranger+things"
    assert str(seen[0].url) == "https://www.oxtorrent.co/recherche/stranger+things"


@pytest.mark.parametrize("category", OXTORRENT_CATEGORIES)
def test_oxtorrent_chemin_de_categorie(category: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=OX_SEARCH)

    source = make_source(OxtorrentSource, transport(handler))
    source.search_request("dune", {"category": category})

    assert seen[0].url.path == f"/recherche/{category}/dune"


def test_oxtorrent_recherche_complete_normalisee() -> None:
    source = make_source(OxtorrentSource, ox_client())
    results = source.search("stranger things")

    assert len(results) == 6
    first = results[0]
    assert first.source == "oxtorrent"
    assert first.kind == "torrent"
    assert first.seeders == 642
    assert first.leechers == 202
    assert first.size == 472698060
    assert first.info_hash == OX_HASH_HEX
    assert first.url == first.magnet
    assert first.page_url.endswith("/torrent/60414/stranger-things-s03e07-french-hdtv")


# ---------------------------------------------------------------------------
# Tailles et dégradation propre
# ---------------------------------------------------------------------------


def test_parse_size_anglais_et_francais() -> None:
    assert parse_size("93.18 GB") == 100051263160
    assert parse_size("450.8 MB") == 472698060
    assert parse_size("450,8 Mo") == 472698060
    assert parse_size("2 TB") == 2 * 1024**4
    assert parse_size("aucune taille") is None


def test_rate_limit_429_devient_une_erreur_lisible_sans_exception() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="Too Many Requests")

    source = make_source(CpasbienSource, transport(handler))
    with pytest.raises(RateLimited) as excinfo:
        source.search_request("stranger things", {})
    assert "429" in str(excinfo.value)
    assert "rate-limit" in str(excinfo.value)

    results = source.search("stranger things")
    assert results == []
    assert source.state.status == STATUS_ERROR
    assert "429" in (source.state.last_error or "")


def test_site_injoignable_marque_la_source_en_erreur() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns down", request=request)

    source = make_source(OxtorrentSource, transport(handler))
    assert source.search("stranger things") == []
    assert source.state.status == STATUS_ERROR
    assert "injoignable" in (source.state.last_error or "") or "ConnectError" in (
        source.state.last_error or ""
    )


def test_probe_signale_une_recherche_vide_en_degrade() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>rien</body></html>")

    source = make_source(CpasbienSource, transport(handler))
    probe = source.probe("matrix")
    assert probe.status == "degraded"
    assert probe.result_count == 0


# ---------------------------------------------------------------------------
# Application : /api/sources et isolation de /api/search
# ---------------------------------------------------------------------------


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "qbit_url": "",
        "qbit_user": "",
        "qbit_pass": "",
        "prowlarr_url": "",
        "prowlarr_api_key": "",
        "db_path": str(tmp_path / "dlhub.sqlite3"),
        "port": 8089,
        "savepath": "/downloads",
        "category": "dl-hub",
        "http_timeout": 2.0,
        "search_timeout": 2.0,
        "grab_timeout": 0.5,
        "ddl_enabled": False,
        "maintenance_enabled": False,
        "cpasbien_enabled": True,
        "oxtorrent_enabled": True,
    }
    values.update(overrides)
    return Settings(**values)


def test_api_sources_liste_cpasbien_et_oxtorrent(tmp_path: Path) -> None:
    client = TestClient(create_app(_settings(tmp_path)))
    payload = client.get("/api/sources").json()

    names = [source["name"] for source in payload["sources"]]
    assert names == ["qbit_plugins", "prowlarr", "cpasbien", "oxtorrent"]
    for source in payload["sources"]:
        if source["name"] in {"cpasbien", "oxtorrent"}:
            assert source["kind"] == "torrent"
            assert source["configured"] is True


def test_api_sources_omet_une_source_desactivee(tmp_path: Path) -> None:
    client = TestClient(create_app(_settings(tmp_path, oxtorrent_enabled=False)))
    names = [source["name"] for source in client.get("/api/sources").json()["sources"]]

    assert "cpasbien" in names
    assert "oxtorrent" not in names


def test_api_search_ne_leve_pas_quand_une_source_est_en_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(self: CpasbienSource, query: str, filters: dict[str, Any]) -> list[Any]:
        raise RateLimited("HTTP 429 (rate-limit) sur cpasbien")

    monkeypatch.setattr(CpasbienSource, "_search", explode)
    settings = _settings(tmp_path, oxtorrent_enabled=False)
    client = TestClient(create_app(settings))
    response = client.post("/api/search", json={"query": "stranger things"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["sources"]["cpasbien"]["status"] == STATUS_ERROR
    assert "429" in payload["sources"]["cpasbien"]["last_error"]
    assert payload["count"] == 0


def test_api_search_transmet_la_categorie_aux_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def fake_search(self, query: str, filters: dict[str, Any]) -> list[Any]:
        captured.update(filters)
        captured["_query"] = query
        return []

    monkeypatch.setattr(CpasbienSource, "_search", fake_search)
    settings = _settings(tmp_path, oxtorrent_enabled=False)
    client = TestClient(create_app(settings))
    response = client.post("/api/search", json={"query": "dune", "category": "series"})

    assert response.status_code == 200
    assert captured["_query"] == "dune"
    assert captured["category"] == "series"
