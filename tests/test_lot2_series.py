"""Lot 2 / #41 : les parseurs DDL couvrent aussi la section séries.

Les fixtures sont deux pages réelles par site : une recherche ``?p=series``
et la fiche d'une saison. Aucun accès réseau n'est nécessaire.

Le test central est ``test_recherche_couvre_films_et_series`` : le double HTTP
renvoie une page films **vide** et la page séries réelle. Si un parseur
retourne à une recherche films uniquement, il ne remonte plus rien.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import pytest

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-series-"), "import.db")
)

from app.clients.jdownloader import JDownloaderClient  # noqa: E402
from app.sources.base import SourceRegistry  # noqa: E402
from app.sources.ddl import (  # noqa: E402
    AnnuaireTelechargementSource,
    ExtremeDownSource,
    ZoneTelechargementSource,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ddl"
LIVE = os.environ.get("DLHUB_LIVE_TESTS") == "1"

SITES = [
    (ZoneTelechargementSource, "zone_telechargement"),
    (ExtremeDownSource, "extreme_down"),
    (AnnuaireTelechargementSource, "annuaire_telechargement"),
]


def _registry(cls: type) -> SourceRegistry:
    return SourceRegistry([(cls.name, "ddl")])


def _fixture(prefix: str, suffix: str) -> str:
    return (FIXTURES / f"{prefix}_series_{suffix}.html").read_text(encoding="utf-8")


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _SeriesSearchHttp:
    """Films vides, séries réelles : prouve que la section séries est interrogée."""

    def __init__(self, prefix: str) -> None:
        self.search_html = _fixture(prefix, "search")
        self.detail_html = _fixture(prefix, "detail")

    def get(self, url: str, params: Optional[dict[str, str]] = None) -> _Response:
        if params is not None:
            if params.get("p") == "series":
                return _Response(self.search_html)
            # Toute autre section (films incluse) ne rend aucun résultat.
            return _Response("<html><body></body></html>")
        return _Response(self.detail_html)


class _FilmOnlyHttp:
    """Ne répond que sur les films : un parseur films-only resterait muet."""

    def get(self, url: str, params: Optional[dict[str, str]] = None) -> _Response:
        return _Response("<html><body></body></html>")


# ---------------------------------------------------------------------------
# Parseurs sur pages réelles figées
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_parse_search_series_remonte_des_saisons(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))

    assert len(items) >= 2, f"{source.name} ne parse aucune série"
    assert all("?p=serie&id=" in item.page_url for item in items)
    assert any("expanse" in item.title.lower() for item in items)


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_parse_detail_series_extrait_un_vrai_lien(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, "search"))
    page_url = items[0].page_url
    detail = source.parse_detail(_fixture(prefix, "detail"), page_url)

    assert detail["download_url"], f"{source.name} ne trouve aucun lien sur une saison"
    assert detail["download_url"].startswith("https://dl-protect.link/")
    assert "rqts-url" not in detail["download_url"]
    assert detail["download_url"] != page_url


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_recherche_couvre_films_et_series(source_cls: type, prefix: str) -> None:
    """Discriminant : la page films est vide, seules les séries répondent."""
    source = source_cls(
        _registry(source_cls),
        client=_SeriesSearchHttp(prefix),  # type: ignore[arg-type]
        configured=True,
    )

    results = source.search("expanse")

    assert results, f"{source.name} ne remonte rien quand les films sont vides"
    assert any("?p=serie&id=" in (result.page_url or "") for result in results)
    # ``enrich`` est borné : au moins une fiche porte le vrai lien, les autres
    # restent à ``url`` vide (jamais la page déguisée en fichier).
    assert any(result.url.startswith("https://dl-protect.link/") for result in results)
    assert all(
        result.url == "" or result.url.startswith("https://dl-protect.link/")
        for result in results
    )


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_recherche_films_seule_echoue_si_series_absentes(
    source_cls: type, prefix: str
) -> None:
    """Contre-preuve : sans la section séries, la même recherche est vide."""
    source = source_cls(
        _registry(source_cls),
        client=_FilmOnlyHttp(),  # type: ignore[arg-type]
        configured=True,
    )
    assert source.search("expanse") == []


def test_toutes_les_sources_ddl_declarent_la_section_series() -> None:
    for source_cls, _prefix in SITES:
        sections = source_cls.search_sections
        assert any(section.get("p") == "series" for section in sections), (
            f"{source_cls.name} ne déclare pas la section séries"
        )
        assert any(section.get("p") == "films" for section in sections), (
            f"{source_cls.name} a perdu la section films"
        )


def test_fusion_sans_doublon_entre_films_et_series() -> None:
    """Une même fiche renvoyée par les deux sections n'apparaît qu'une fois."""

    class _SameInBothSections:
        def __init__(self, html: str, detail: str) -> None:
            self.html = html
            self.detail = detail

        def get(self, url: str, params: Optional[dict[str, str]] = None) -> _Response:
            if params is not None:
                return _Response(self.html)
            return _Response(self.detail)

    source = ZoneTelechargementSource(
        _registry(ZoneTelechargementSource),
        client=_SameInBothSections(  # type: ignore[arg-type]
            _fixture("zone_telechargement", "search"),
            _fixture("zone_telechargement", "detail"),
        ),
        configured=True,
    )
    results = source.search("expanse")
    page_urls = [result.page_url for result in results]
    assert len(page_urls) == len(set(page_urls))


# ---------------------------------------------------------------------------
# Le lien de saison produit un .crawljob valide
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_lien_de_saison_ecrit_un_crawljob(
    source_cls: type, prefix: str, tmp_path: Path
) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    detail = source.parse_detail(
        _fixture(prefix, "detail"),
        f"{source.base_url}/?p=serie&id=1-saison-test",
    )
    url = detail["download_url"]
    assert url

    path = JDownloaderClient(str(tmp_path)).enqueue(
        url, package_name="The Expanse - Saison 1", comment="dl-hub #41"
    )

    assert path.suffix == ".crawljob"
    body = path.read_text(encoding="utf-8")
    assert f"text={url}\n" in body
    assert "packageName=The Expanse - Saison 1\n" in body
    assert "autoStart=TRUE\n" in body


# ---------------------------------------------------------------------------
# Réseau réel (sauté par défaut)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not LIVE, reason="DLHUB_LIVE_TESTS=1 requis (accès réseau réel)")
@pytest.mark.parametrize("source_cls,prefix", SITES)
def test_live_recherche_series_reelle(source_cls: type, prefix: str) -> None:
    source = source_cls(_registry(source_cls), configured=True)
    try:
        results = source.search("expanse")
    finally:
        source.close()

    assert results, f"{source.name} ne renvoie aucune série en réel"
    assert any("?p=serie&id=" in (result.page_url or "") for result in results)
    assert any(result.url.startswith("https://dl-protect.link/") for result in results)

