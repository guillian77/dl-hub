"""Source torrent Cpasbien (``cpasbien.ws``).

Recherche : ``POST /`` avec le champ form-urlencoded ``torrentSearch=<query>``.
Le site répond ``302`` vers ``/recherche/<query>`` ; ``follow_redirects``
transforme la redirection en ``GET`` et rend la page de résultats.

Catégorie : ``GET /recherche/<catégorie>/<query>`` (les liens de navigation
sont ``/category/<slug>`` ; poster dessus ne filtre pas, vérifié en direct).

Résultats : tableau ``table.table-corps``, liens ``a.titre[href^="/detail/"]``
portant le nom de release, taille dans ``div.poid``, seeds dans
``span.seed_ok``, leechs dans ``div.down``.

Fiche ``/detail/<id>`` : titre dans ``<title>`` (suffixe « - Torrent sur
Cpasbien »), taille après « Poids du fichier: », seeds/leechs dans
``span.seed_ok`` / ``span.seed_nok`` et info-hash hexadécimal dans
``href="/get_torrents/<40 hex>"``.

Le site applique un rate-limit ``429`` quand les requêtes s'enchaînent :
``min_interval`` espace les appels et un 429 devient un message lisible
(:class:`RateLimited`), absorbé par :class:`BaseSource.search`.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from selectolax.lexbor import LexborHTMLParser

from app.models import Result
from app.sources.torrent_base import (
    ScrapedTorrentSource,
    build_magnet,
    page_title,
    parse_size,
    result_from_item,
    to_int,
)

# Catégories réelles du site : /category/series, /category/films, …
CATEGORIES = ("series", "films", "musique", "jeux-pc", "ebooks")

_DETAIL_HREF = re.compile(r"^/detail/(\d+)$")
_TORRENT_HREF = re.compile(r"/get_torrents/([0-9a-fA-F]{40})")
_DETAIL_SIZE = re.compile(
    r"Poids du fichier\s*:\s*([\d.,]+\s*[KMGT](?:O|B)?)", re.IGNORECASE
)


class CpasbienSource(ScrapedTorrentSource):
    name = "cpasbien"
    base_url = "https://www.cpasbien.ws"
    min_interval = 1.0
    detail_limit = 6

    # --- Recherche ----------------------------------------------------
    def search_request(self, query: str, filters: dict[str, Any]):
        """Recherche globale en POST, recherche catégorielle en GET.

        Le formulaire de la racine n'a pas d'``action`` : il poste toujours
        ``torrentSearch`` sur ``/``. Poster sur ``/category/<slug>`` renvoie
        un 302 vers ``/recherche/<query>`` **sans** filtre — vérifié en
        direct. La recherche filtrée passe donc par
        ``GET /recherche/<slug>/<query>`` (13 résultats « series » contre 32
        en global pour « stranger things »).

        Une catégorie inconnue est ignorée plutôt que concaténée dans l'URL :
        on ne construit jamais un chemin arbitraire depuis un filtre client.
        """
        category = str(filters.get("category") or "").strip().lower()
        if category in CATEGORIES:
            return self._get(f"/recherche/{category}/{quote(query.strip(), safe='')}")
        return self._post("/", {"torrentSearch": query})

    def parse_search(self, html: str) -> list[dict[str, Any]]:
        tree = LexborHTMLParser(html)
        items: list[dict[str, Any]] = []
        for row in tree.css("table.table-corps tr"):
            link = row.css_first("a.titre[href]")
            if link is None:
                continue
            href = (link.attributes.get("href") or "").strip()
            if not _DETAIL_HREF.match(href):
                continue
            title = " ".join((link.attributes.get("title") or "").split())
            if not title:
                node = row.css_first("div.maxi")
                title = " ".join(node.text(strip=True).split()) if node else ""
            if not title:
                continue
            size_node = row.css_first("div.poid")
            seed_node = row.css_first("span.seed_ok")
            leech_node = row.css_first("div.down")
            items.append(
                {
                    "title": title,
                    "page_url": self.base_url + href,
                    "size": parse_size(size_node.text(strip=True) if size_node else None),
                    "seeders": to_int(seed_node.text(strip=True) if seed_node else None),
                    "leechers": to_int(leech_node.text(strip=True) if leech_node else None),
                }
            )
        return items

    # --- Fiche --------------------------------------------------------
    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        tree = LexborHTMLParser(html)
        title = page_title(html)
        text = tree.body.text(separator="\n", strip=True) if tree.body else html
        size = _DETAIL_SIZE.search(text)
        seed_node = tree.css_first("span.seed_ok")
        leech_node = tree.css_first("span.seed_nok")
        hash_match = _TORRENT_HREF.search(html)
        info_hash = hash_match.group(1).lower() if hash_match else None
        magnet = build_magnet(info_hash, title) if info_hash and title else None
        return {
            "title": title,
            "size": parse_size(size.group(1)) if size else None,
            "seeders": to_int(seed_node.text(strip=True)) if seed_node else None,
            "leechers": to_int(leech_node.text(strip=True)) if leech_node else None,
            "info_hash": info_hash,
            "magnet": magnet,
        }

    # --- Normalisation ------------------------------------------------
    def _to_result(self, item: dict[str, Any]) -> Result:
        # L'aimant est reconstruit avec le nom de release réellement exposé
        # dans ``title`` : la fiche cpasbien le réécrit en français, et
        # l'affichage qBittorrent doit rester le nom du résultat.
        info_hash = item.get("info_hash")
        magnet = build_magnet(info_hash, item["title"]) if info_hash else item.get("magnet")
        return result_from_item(
            source=self.name,
            title=item["title"],
            page_url=item["page_url"],
            size=item.get("size"),
            seeders=item.get("seeders"),
            leechers=item.get("leechers"),
            magnet=magnet,
            info_hash=info_hash,
        )
