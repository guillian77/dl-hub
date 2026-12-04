"""Parseur Zone-Téléchargement (mirroir .design, ex-.ws).

Recherche : ``GET /?p=films&search=<query>`` et ``/?p=series&search=<query>``.
Résultats : blocs ``div.cover_global``. Fiche : ``/?p=film&id=<id-slug>`` ou
``/?p=serie&id=<id-slug>`` (une fiche de série liste les épisodes).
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
    parse_date_fr,
    parse_size,
)

_FIELD = {
    "qualite": re.compile(r"Qualité\s*:\s*([^\n]+)", re.IGNORECASE),
    "langue": re.compile(r"Langue\s*:\s*([^\n]+)", re.IGNORECASE),
    "taille": re.compile(r"Taille du fichier\s*:\s*([^\n]+)", re.IGNORECASE),
}


class ZoneTelechargementSource(DdlSource):
    name = "zone_telechargement"
    base_url = "https://www.zone-telechargement.design"

    def parse_search(self, html: str) -> list[DdlItem]:
        tree = LexborHTMLParser(html)
        items: list[DdlItem] = []
        for block in tree.css("div.cover_global"):
            link = block.css_first(
                'a[href*="p=film&id="], a[href*="p=serie&id="]'
            )
            heading = block.css_first(".cover_infos_title a") or link
            if link is None or heading is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            title = heading.text(strip=True, separator=" ")
            if not href or not title or not is_ddl_detail_href(href):
                continue
            release = block.css_first(".detail_release")
            release_text = release.text(strip=True, separator=" ") if release else ""
            published = block.css_first("time")
            items.append(
                DdlItem(
                    title=title,
                    page_url=self._absolute(href),
                    quality=detect_quality(release_text),
                    language=detect_language_fr(release_text),
                    published_at=parse_date_fr(
                        published.text(strip=True) if published else None
                    ),
                )
            )
        return items

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        tree = LexborHTMLParser(html)
        text = tree.body.text(separator="\n", strip=True) if tree.body else html
        quality = _FIELD["qualite"].search(text)
        language = _FIELD["langue"].search(text)
        size = _FIELD["taille"].search(text)
        return {
            "download_url": first_download_link(html),
            "size": parse_size(size.group(1)) if size else None,
            "language": detect_language_fr(language.group(1)) if language else None,
            "quality": detect_quality(quality.group(1)) if quality else None,
        }

    def _absolute(self, href: str) -> str:
        if href.startswith("http"):
            return href
        return f"{self.base_url}/{href.lstrip('/')}"
