"""Source torrent Oxtorrent (``oxtorrent.co``).

Recherche : ``GET /recherche/<query>``, query encodée avec des ``+``
(``/recherche/stranger+things``). Un préfixe de catégorie est accepté par le
site : ``/recherche/1080p/<q>``, ``/recherche/series/<q>``, etc.

Résultats : tableau ``table.table-hover``, liens ``a[href^="/torrent/"]``
(libellé = nom de release), colonnes taille / seeds / leechs en texte.

Fiche ``/torrent/<id>/<slug>`` : aimant complet (info-hash base32, trackers)
dans ``div.btn-download a[href^="magnet:"]`` ; taille, seeds et leechs dans le
tableau de la fiche. Aucun fichier ``.torrent`` n'est exposé en lien direct.
"""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import quote_plus

from selectolax.lexbor import LexborHTMLParser

from app.models import Result, info_hash_from_magnet
from app.sources.torrent_base import (
    ScrapedTorrentSource,
    page_title,
    parse_size,
    result_from_item,
    to_int,
)

# Préfixes réels observés dans les liens de filtres de la page de recherche.
CATEGORIES = (
    "1080p",
    "720p",
    "films",
    "series",
    "films-french",
    "films-vostfr",
)

_TORRENT_HREF = re.compile(r"^/torrent/\d+/[^/]+/?$")
_DETAIL_SIZE = re.compile(
    r"Poids du fichier\s*:\s*([\d.,]+\s*[KMGT](?:O|B)?)", re.IGNORECASE
)


class OxtorrentSource(ScrapedTorrentSource):
    name = "oxtorrent"
    base_url = "https://www.oxtorrent.co"
    # Site tolérant : pas d'intervalle imposé, mais les fiches restent lues
    # séquentiellement et bornées par ``detail_limit``.
    min_interval = 0.0
    detail_limit = 6

    # --- Recherche ----------------------------------------------------
    def search_request(self, query: str, filters: dict[str, Any]):
        category = str(filters.get("category") or "").strip().lower()
        prefix = f"{category}/" if category in CATEGORIES else ""
        return self._get(f"/recherche/{prefix}{quote_plus(query.strip())}")

    def parse_search(self, html: str) -> list[dict[str, Any]]:
        tree = LexborHTMLParser(html)
        items: list[dict[str, Any]] = []
        for row in tree.css("table.table-hover tr"):
            link = row.css_first('a[href^="/torrent/"]')
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            if not _TORRENT_HREF.match(href):
                continue
            title = " ".join(link.text(strip=True).split())
            if not title:
                continue
            cells = [cell.text(strip=True) for cell in row.css("td")]
            items.append(
                {
                    "title": title,
                    "page_url": self.base_url + href,
                    "size": parse_size(cells[1]) if len(cells) > 1 else None,
                    "seeders": to_int(cells[2]) if len(cells) > 2 else None,
                    "leechers": to_int(cells[3]) if len(cells) > 3 else None,
                }
            )
        return items

    # --- Fiche --------------------------------------------------------
    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        tree = LexborHTMLParser(html)
        magnet: Optional[str] = None
        for node in tree.css("a[href]"):
            href = (node.attributes.get("href") or "").strip()
            if href.startswith("magnet:"):
                magnet = href
                break
        text = tree.body.text(separator="\n", strip=True) if tree.body else html
        size = _DETAIL_SIZE.search(text)
        seed_match = re.search(r"Seeders\s*:\s*(\d+)", text, re.IGNORECASE)
        leech_match = re.search(r"Leechers\s*:\s*(\d+)", text, re.IGNORECASE)
        return {
            "title": page_title(html),
            "size": parse_size(size.group(1)) if size else None,
            "seeders": int(seed_match.group(1)) if seed_match else None,
            "leechers": int(leech_match.group(1)) if leech_match else None,
            "info_hash": info_hash_from_magnet(magnet),
            "magnet": magnet,
        }

    # --- Normalisation ------------------------------------------------
    def _to_result(self, item: dict[str, Any]) -> Result:
        return result_from_item(
            source=self.name,
            title=item["title"],
            page_url=item["page_url"],
            size=item.get("size"),
            seeders=item.get("seeders"),
            leechers=item.get("leechers"),
            magnet=item.get("magnet"),
            info_hash=item.get("info_hash"),
        )
