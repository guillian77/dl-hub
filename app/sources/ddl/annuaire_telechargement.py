"""Parseur Annuaire-Téléchargement (mirroir .design).

Recherche : ``GET /?p=films&search=<query>`` et ``/?p=series&search=<query>``.
Résultats : cartes ``div.statcard-fiche`` dans un lien. Fiche :
``/?p=film&id=<id-slug>`` ou ``/?p=serie&id=<id-slug>``.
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

_YEAR = re.compile(r"/\s*(\d{4})\s*$")
_FIELD = {
    "qualite": re.compile(r"Qualité\s*:\s*([^\n]+)", re.IGNORECASE),
    "langue": re.compile(r"Langue\s*:\s*([^\n]+)", re.IGNORECASE),
}


def _version_tag(card) -> str:
    """Le badge VF/VOSTFR est un ``img`` dont le libellé est dans l'attribut."""
    image = card.css_first("img.fvlogo")
    if image is None:
        return ""
    return (
        image.attributes.get("data-original-title")
        or image.attributes.get("title")
        or ""
    )



class AnnuaireTelechargementSource(DdlSource):
    name = "annuaire_telechargement"
    base_url = "https://www.annuaire-telechargement.design"

    def parse_search(self, html: str) -> list[DdlItem]:
        tree = LexborHTMLParser(html)
        items: list[DdlItem] = []
        for card in tree.css("div.statcard-fiche"):
            link = card.parent
            if link is None or link.tag != "a":
                continue
            href = (link.attributes.get("href") or "").strip()
            title_node = card.css_first(".titref")
            if not href or title_node is None or not is_ddl_detail_href(href):
                continue
            title = title_node.text(strip=True, separator=" ")
            if not title:
                continue
            qualif = card.css_first(".qualif")
            qualif_text = qualif.text(strip=True, separator=" ") if qualif else ""
            year = _YEAR.search(qualif_text)
            items.append(
                DdlItem(
                    title=title,
                    page_url=self._absolute(href),
                    quality=detect_quality(qualif_text),
                    language=detect_language_fr(
                        _version_tag(card) or qualif_text
                    ),
                    published_at=(
                        f"{year.group(1)}-01-01T00:00:00" if year else None
                    ),
                )
            )
        return items

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        tree = LexborHTMLParser(html)
        text = tree.body.text(separator="\n", strip=True) if tree.body else html
        quality = _FIELD["qualite"].search(text)
        language = _FIELD["langue"].search(text)
        size_node = tree.css_first(".fichetaille")
        return {
            "download_url": first_download_link(html),
            "size": parse_size(
                size_node.text(strip=True) if size_node else None
            ),
            "language": detect_language_fr(language.group(1)) if language else None,
            "quality": detect_quality(quality.group(1)) if quality else None,
        }

    def _absolute(self, href: str) -> str:
        if href.startswith("http"):
            return href
        return f"{self.base_url}/{href.lstrip('/')}"
