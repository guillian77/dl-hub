"""Parseur Wawacity (mirroir ``.design``).

Recherche : ``GET /?p=films&search=<query>`` et ``/?p=series&search=<query>``.
Le paramètre ``?p=recherche&q=…`` ne filtre rien : il renvoie la page des
derniers ajouts. Résultats : cartes ``div.wa-sub-block.wa-post-detail-item``,
titre dans ``.wa-sub-block-title a`` (qualité et version incluses). Fiche :
``/?p=film&id=<id-slug>`` ou ``/?p=serie&id=<id-slug>``.

Les liens de téléchargement des fiches passent par ``dl-protect.link`` : le
parseur retient le premier lien réel (les liens premium ``rqts-url`` sont
ignorés), comme les autres sources DDL.
"""

from __future__ import annotations

import re
import unicodedata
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

_FIELD = {
    "qualite": re.compile(r"Qualité\s*:\s*\n?\s*([^\n]+)", re.IGNORECASE),
    "langue": re.compile(r"Langue\s*:\s*\n?\s*([^\n]+)", re.IGNORECASE),
    "taille": re.compile(r"Taille\s*:\s*\n?\s*([^\n]+)", re.IGNORECASE),
}


def _fold(text: str) -> str:
    """Minuscules sans accents, pour comparer un titre et la requête."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def _query_tokens(query: str) -> list[str]:
    return [token for token in re.findall(r"\w{2,}", _fold(query))]


class WawacitySource(DdlSource):
    name = "wawacity"
    base_url = "https://www.wawacity.design"
    search_params = {"p": "films", "search": "{query}"}
    search_sections = (
        {"p": "films", "search": "{query}"},
        {"p": "series", "search": "{query}"},
    )

    def parse_search(self, html: str) -> list[DdlItem]:
        tree = LexborHTMLParser(html)
        items: list[DdlItem] = []
        for card in tree.css("div.wa-sub-block.wa-post-detail-item"):
            link = card.css_first(".wa-sub-block-title a")
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            title = " ".join(link.text(strip=True, separator=" ").split())
            if not href or not title or not is_ddl_detail_href(href):
                continue
            items.append(
                DdlItem(
                    title=title,
                    page_url=self._absolute(href),
                    quality=detect_quality(title),
                    language=detect_language_fr(title),
                )
            )
        return items

    def refine_items(self, items: list[DdlItem], query: str) -> list[DdlItem]:
        """Écarte les derniers ajouts servis quand une section n'a rien.

        Sans résultat, Wawacity renvoie dix fiches récentes : « dexter » en
        films remonterait « Rocketman ». dl-hub cherche des titres, on garde
        donc les fiches dont le titre porte un mot de la requête.
        """
        tokens = _query_tokens(query)
        if not tokens:
            return items
        return [
            item
            for item in items
            if any(token in _fold(item.title) for token in tokens)
        ]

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
