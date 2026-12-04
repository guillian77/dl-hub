"""Parseur Extreme-Download (mirroir .design, ex-.top/.al).

Recherche : ``GET /?p=films&search=<query>`` et ``/?p=series&search=<query>``.
Résultats : liens ``a.top-last.thumbnails``. Fiche : ``/?p=film&id=<id-slug>``
ou ``/?p=serie&id=<id-slug>`` (une fiche de série liste les épisodes).
"""

from __future__ import annotations

import re
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from app.sources.ddl.base import (
    DdlItem,
    DdlSource,
    detect_language_fr,
    detect_quality,
    first_download_link,
    is_ddl_detail_href,
    parse_size,
)

# Fiche de série : le nom seul ne dit ni la saison ni la version.
_SERIE_HREF = re.compile(r"[?&]p=serie&id=", re.IGNORECASE)


def _one_space(text: str) -> str:
    return " ".join(text.split())


class ExtremeDownSource(DdlSource):
    name = "extreme_down"
    base_url = "https://www.extreme-down.design"

    def parse_search(self, html: str) -> list[DdlItem]:
        tree = LexborHTMLParser(html)
        items: list[DdlItem] = []
        for link in tree.css("a.top-last.thumbnails"):
            href = (link.attributes.get("href") or "").strip()
            title_node = link.css_first(".top-title")
            if not href or title_node is None or not is_ddl_detail_href(href):
                continue
            title = title_node.text(strip=True, separator=" ")
            if not title:
                continue
            release = link.css_first(".top-lasttitle")
            release_text = release.text(strip=True, separator=" ") if release else ""
            release_text = _one_space(release_text)
            # Les cartes films portent un titre complet (``Avatar : la voie de
            # l'eau``) : inchangées. Les cartes séries n'exposent que le nom ;
            # saison et version vivent dans ``.top-lasttitle`` (« S01 VF
            # (+E10) »). Sans ce suffixe, 12 saisons deviennent « The Expanse ».
            if release_text and _SERIE_HREF.search(href):
                title = f"{_one_space(title)} {release_text}"
            year = link.css_first(".top-year")
            published = f"{year.text(strip=True)}-01-01T00:00:00" if year else None
            items.append(
                DdlItem(
                    title=title,
                    page_url=self._absolute(href),
                    quality=detect_quality(release_text),
                    language=detect_language_fr(release_text),
                    published_at=published,
                )
            )
        return items

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        tree = LexborHTMLParser(html)
        fields: dict[str, str] = {}
        for cell in tree.css("table tr td"):
            key_node = cell.css_first("strong")
            value_node = cell.css_first("span")
            if key_node is None or value_node is None:
                continue
            key = key_node.text(strip=True).lower()
            if key in {"qualité", "langue", "taille"}:
                fields[key] = value_node.text(strip=True, separator=" ")
        return {
            "download_url": first_download_link(html),
            "size": parse_size(fields.get("taille")),
            "language": detect_language_fr(fields.get("langue")),
            "quality": detect_quality(fields.get("qualité")),
        }

    def _absolute(self, href: str) -> str:
        if href.startswith("http"):
            return href
        return f"{self.base_url}/{href.lstrip('/')}"
