"""Parseur Zone-Annuaire (mirroir ``.design``).

Recherche : ``GET /?p=films&search=<query>`` et ``/?p=series&search=<query>``.
Résultats : tableaux de couvertures ``img.aff1`` dans ``#content`` ; le titre,
la qualité, la langue et la taille vivent dans l'attribut ``onmouseover``
(``Tip('<b>Titre</b>…<b>Qualité :</b> …')``). Fiche :
``/?p=film&id=<id-slug>`` ou ``/?p=serie&id=<id-slug>``.

Les liens de téléchargement des fiches passent par ``dl-protect.link`` (même
backend que Zone-Téléchargement) ; le parseur retient le premier lien réel.
"""

from __future__ import annotations

import html as html_module
import re
import unicodedata
from typing import Any, Optional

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

_TIP_TITLE = re.compile(r"<b>(.*?)</b>", re.IGNORECASE | re.DOTALL)
_TIP_FIELD = {
    "qualite": re.compile(r"Qualité\s*:</b>\s*([^<]+)", re.IGNORECASE),
    "langue": re.compile(r"(?:Langue|Catégorie)\s*:</b>\s*([^<]+)", re.IGNORECASE),
    "taille": re.compile(r"Taille\s*:</b>\s*([^<]+)", re.IGNORECASE),
}
_TIP_DATE = re.compile(r"Ajoute le <i>([^<]+)</i>", re.IGNORECASE)
_DETAIL_TAGS = re.compile(r"\.:\s*\n?\s*([^\n:]+?)\s*\n?:\.", re.IGNORECASE)
_FILENAME_SIZE = re.compile(r"\((\d+(?:[.,]\d+)?\s*[KMGTP]?o)\)", re.IGNORECASE)


def _clean(text: str) -> str:
    return " ".join(html_module.unescape(text).split())


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def _query_tokens(query: str) -> list[str]:
    return [token for token in re.findall(r"\w{2,}", _fold(query))]


def _tip_fields(tip: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for key, pattern in _TIP_FIELD.items():
        match = pattern.search(tip)
        if match:
            fields[key] = _clean(match.group(1))
    return fields


class ZoneAnnuaireSource(DdlSource):
    name = "zone_annuaire"
    base_url = "https://www.zone-annuaire.design"
    search_params = {"p": "films", "search": "{query}"}
    search_sections = (
        {"p": "films", "search": "{query}"},
        {"p": "series", "search": "{query}"},
    )

    def parse_search(self, html: str) -> list[DdlItem]:
        tree = LexborHTMLParser(html)
        content = tree.css_first("#content") or tree
        items: list[DdlItem] = []
        seen: set[str] = set()
        for link in content.css("a[onmouseover]"):
            href = (link.attributes.get("href") or "").strip()
            if not href or not is_ddl_detail_href(href) or href in seen:
                continue
            tip = link.attributes.get("onmouseover") or ""
            title_match = _TIP_TITLE.search(tip)
            if title_match is None:
                continue
            base_title = _clean(title_match.group(1))
            if not base_title:
                continue
            seen.add(href)
            fields = _tip_fields(tip)
            quality = fields.get("qualite", "")
            language = fields.get("langue", "")
            title = base_title
            # Le tip sépare titre et badges ; on recompose le titre comme les
            # autres sources (``Matrix [DVDRIP] - MULTI (TRUEFRENCH)``).
            if quality and quality.upper() not in title.upper():
                title = f"{title} [{quality}]"
            if language and language.upper() not in title.upper():
                title = f"{title} - {language}"
            published: Optional[str] = None
            date_match = _TIP_DATE.search(tip)
            if date_match:
                published = self._iso_date(date_match.group(1))
            items.append(
                DdlItem(
                    title=title,
                    page_url=self._absolute(href),
                    size=parse_size(fields.get("taille")),
                    quality=detect_quality(quality),
                    language=detect_language_fr(language),
                    published_at=published,
                )
            )
        return items

    def refine_items(self, items: list[DdlItem], query: str) -> list[DdlItem]:
        """Même repli que Wawacity : filtrer les derniers ajouts hors sujet."""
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
        tags = _DETAIL_TAGS.search(text)
        tag_text = _clean(tags.group(1)) if tags else ""
        size_match = _FILENAME_SIZE.search(text)
        return {
            "download_url": first_download_link(html),
            "size": parse_size(size_match.group(1)) if size_match else None,
            "language": detect_language_fr(tag_text) if tag_text else None,
            "quality": detect_quality(tag_text) if tag_text else None,
        }

    @staticmethod
    def _iso_date(text: str) -> Optional[str]:
        match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
        if not match:
            return None
        day, month, year = (int(part) for part in match.groups())
        return f"{year:04d}-{month:02d}-{day:02d}T00:00:00"

    def _absolute(self, href: str) -> str:
        if href.startswith("http"):
            return href
        return f"{self.base_url}/{href.lstrip('/')}"
