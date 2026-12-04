"""Lot 2 / #44 : les titres de séries gardent saison et version.

Extreme-Download n'exposait que ``.top-title`` (« The Expanse ») et jetait le
libellé ``.top-lasttitle`` (« S01 VF (+E10) ») : 12 résultats indiscernables,
``packageName`` du ``.crawljob`` sans saison. Les fixtures sont des pages
réelles (recherche ``?p=series``) figées pour expanse, kaamelott et
breaking bad.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Optional

import pytest

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-titres-"), "import.db")
)

from app.clients.jdownloader import JDownloaderClient  # noqa: E402
from app.sources.base import SourceRegistry  # noqa: E402
from app.sources.ddl import (  # noqa: E402
    AnnuaireTelechargementSource,
    ExtremeDownSource,
    ZoneTelechargementSource,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ddl"

SOURCES = [
    (ZoneTelechargementSource, "zone_telechargement"),
    (ExtremeDownSource, "extreme_down"),
    (AnnuaireTelechargementSource, "annuaire_telechargement"),
]

# (source, préfixe de fixture) — plusieurs séries pour ne pas dépendre d'une page.
CAS = [
    (ZoneTelechargementSource, "zone_telechargement", "expanse"),
    (ZoneTelechargementSource, "zone_telechargement", "kaamelott"),
    (ZoneTelechargementSource, "zone_telechargement", "breaking_bad"),
    (ExtremeDownSource, "extreme_down", "expanse"),
    (ExtremeDownSource, "extreme_down", "kaamelott"),
    (ExtremeDownSource, "extreme_down", "breaking_bad"),
    (AnnuaireTelechargementSource, "annuaire_telechargement", "expanse"),
    (AnnuaireTelechargementSource, "annuaire_telechargement", "kaamelott"),
    (AnnuaireTelechargementSource, "annuaire_telechargement", "breaking_bad"),
]

_SAISON_HREF = re.compile(r"saison(\d+)", re.IGNORECASE)
_VERSION = re.compile(r"\b(VF|VOSTFR|TRUEFRENCH|MULTI)\b")


def _registry(cls: type) -> SourceRegistry:
    return SourceRegistry([(cls.name, "ddl")])


def _fixture(prefix: str, serie: str) -> str:
    if serie == "expanse":
        name = f"{prefix}_series_search.html"
    else:
        name = f"{prefix}_series_search_{serie}.html"
    return (FIXTURES / name).read_text(encoding="utf-8")


def _season_in_title(title: str, season: int) -> bool:
    """Accepte ``Saison 3`` (zone/annuaire) et ``S03`` (extreme_down)."""
    return bool(
        re.search(rf"saison\s*{season}\b", title, re.IGNORECASE)
        or re.search(rf"\bs0*{season}\b", title, re.IGNORECASE)
    )


@pytest.mark.parametrize("source_cls,prefix,serie", CAS)
def test_titre_de_serie_contient_la_saison(
    source_cls: type, prefix: str, serie: str
) -> None:
    """Discriminant #44 : le titre doit rendre la saison lisible."""
    source = source_cls(_registry(source_cls), configured=True)
    items = source.parse_search(_fixture(prefix, serie))

    series = [i for i in items if "p=serie&id=" in i.page_url]
    assert series, f"{source.name}/{serie} ne parse aucune série"

    for item in series:
        match = _SAISON_HREF.search(item.page_url)
        assert match, f"URL de série sans saison : {item.page_url}"
        season = int(match.group(1))
        assert _season_in_title(item.title, season), (
            f"{source.name}/{serie} : titre amputé « {item.title} » "
            f"pour {item.page_url} (saison {season} absente)"
        )


@pytest.mark.parametrize("source_cls,prefix", [SOURCES[1]])
def test_titres_de_series_distincts(source_cls: type, prefix: str) -> None:
    """Deux saisons (ou deux versions) ne peuvent pas porter le même titre.

    Zone/Annuaire exposent déjà « Saison N » dans le titre ; leurs cartes
    VF/VOSTFR d'une même saison partagent ce libellé, comportement historique
    inchangé. Le défaut #44 est propre à extreme_down.
    """
    source = source_cls(_registry(source_cls), configured=True)
    items = [i for i in source.parse_search(_fixture(prefix, "expanse")) if "p=serie&id=" in i.page_url]

    titles = [i.title for i in items]
    assert len(titles) == len(set(titles)), (
        f"{source.name} : titres indiscernables : {sorted(titles)[:5]}"
    )


@pytest.mark.parametrize("serie", ["expanse", "kaamelott", "breaking_bad"])
def test_extreme_down_titre_reprend_le_libelle_de_la_page(serie: str) -> None:
    """Detail : la version (VF/VOSTFR) affichée sur la carte est dans le titre."""
    source = ExtremeDownSource(_registry(ExtremeDownSource), configured=True)
    page = _fixture("extreme_down", serie)
    items = [i for i in source.parse_search(page) if "p=serie&id=" in i.page_url]
    assert items

    versions = [_VERSION.findall(i.title) for i in items]
    # La page expanse mêle VF, VOSTFR et MULTI : le titre doit suivre.
    seen = {v for group in versions for v in group}
    if serie == "expanse":
        assert {"VF", "VOSTFR"} <= seen, f"versions absentes des titres : {seen}"
    else:
        assert seen, f"aucune version (VF/VOSTFR/…) dans les titres {serie}"

    # Aucun titre ne doit être réduit au seul nom de la série.
    names = {"expanse": "The Expanse", "kaamelott": "Kaamelott", "breaking_bad": "Breaking Bad"}
    assert all(i.title.strip() != names[serie] for i in items), (
        f"titre amputé revenu pour {serie}"
    )
    # Chaque titre commence par le nom de la série, suivi du libellé de la page.
    assert all(i.title.startswith(names[serie]) for i in items)
    assert all(re.search(r"\bS\d{2}\b", i.title) for i in items), (
        f"libellé de saison perdu : {[i.title for i in items][:3]}"
    )


def test_extreme_down_films_inchanges() -> None:
    """Contre-preuve : le correctif séries ne touche pas les fiches films."""
    source = ExtremeDownSource(_registry(ExtremeDownSource), configured=True)
    page = (FIXTURES / "extreme_down_search.html").read_text(encoding="utf-8")
    items = source.parse_search(page)
    films = [i for i in items if "p=film&id=" in i.page_url]
    assert films
    for item in films:
        assert not _VERSION.search(item.title), (
            f"un film a été suffixé par erreur : {item.title!r}"
        )
        assert not re.search(r"\b(?:S\d{2}|Saison\s*\d)\b", item.title, re.I)


@pytest.mark.parametrize("source_cls,prefix", [(ExtremeDownSource, "extreme_down")])
def test_grab_ecrit_un_package_name_avec_la_saison(
    source_cls: type, prefix: str, tmp_path: Path
) -> None:
    """.crawljob : ``packageName`` reprend le titre, donc contient la saison."""

    class _SeriesHttp:
        def __init__(self, search_html: str, detail_html: str) -> None:
            self.search_html = search_html
            self.detail_html = detail_html

        def get(self, url: str, params: Optional[dict[str, str]] = None):
            class _R:
                def __init__(self, text: str) -> None:
                    self.text = text

                def raise_for_status(self) -> None:
                    return None

            if params is not None:
                return _R(self.search_html if params.get("p") == "series" else "<html></html>")
            return _R(self.detail_html)

    source = source_cls(
        _registry(source_cls),
        client=_SeriesHttp(  # type: ignore[arg-type]
            _fixture(prefix, "expanse"),
            (FIXTURES / "extreme_down_series_detail.html").read_text(encoding="utf-8"),
        ),
        configured=True,
        detail_limit=0,
    )
    results = source.search("expanse")
    result = next(r for r in results if "saison2" in (r.page_url or ""))
    assert _season_in_title(result.title, 2), result.title

    path = JDownloaderClient(str(tmp_path)).enqueue(
        "https://dl-protect.link/abc", package_name=result.title, comment="dl-hub #44"
    )
    body = path.read_text(encoding="utf-8")
    package = re.search(r"^packageName=(.*)$", body, re.MULTILINE)
    assert package, body
    assert package.group(1) == result.title
    assert _season_in_title(package.group(1), 2), package.group(1)
    assert "\n" not in package.group(1)
