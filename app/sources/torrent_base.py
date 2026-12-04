"""Socle commun des sources torrent scrapées (sites français).

Aucun navigateur headless : la page de recherche est récupérée en HTTP puis
analysée avec selectolax/lexbor. Les parseurs sont des fonctions pures
(``parse_search`` / ``parse_detail``), testables hors réseau sur des fixtures
HTML réelles.

Deux règles portent la robustesse de ces sources :

- l'isolation par source est déjà assurée par :class:`BaseSource.search` ; une
  page en 429 ou un site injoignable ne doit jamais faire échouer ``/api/search`` ;
- les sites limitent le débit (cpasbien répond ``429`` quand on enchaîne), donc
  chaque source peut imposer un intervalle minimal entre deux requêtes. Cela
  espace les lectures de fiches sans paralléliser les appels.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Optional
from urllib.parse import quote

import httpx
from selectolax.lexbor import LexborHTMLParser

from app.models import Result, detect_language
from app.sources.base import (
    STATUS_DEGRADED,
    STATUS_OK,
    BaseSource,
    ProbeResult,
    SourceRegistry,
    classify_probe_error,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.7",
}

# Tailles des deux sites : « 93.18 GB » (cpasbien) et « 450.8 MB » (oxtorrent).
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(K|M|G|T)(?:O|B)?\b", re.IGNORECASE)
_SIZE_FACTORS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}

_QUALITY = re.compile(
    r"\b(2160P|1080P|720P|480P|4K|UHD|BLURAY|BLU-RAY|BDRIP|BRRIP|DVDRIP|"
    r"HDRIP|WEB-?DL|WEBRIP|HDTV)\b",
    re.IGNORECASE,
)

_TITLE_SUFFIX = re.compile(r"\s*-\s*Torrent sur .*$", re.IGNORECASE)


class RateLimited(RuntimeError):
    """Le site a répondu ``429`` : message lisible, pas une trace HTTP brute."""


def parse_size(text: Optional[str]) -> Optional[int]:
    """Convertit ``93.18 GB`` / ``450,8 Mo`` en octets (base 1024)."""
    if not text:
        return None
    match = _SIZE.search(text)
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    return int(value * _SIZE_FACTORS[match.group(2).upper()])


def detect_quality(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    match = _QUALITY.search(text)
    return match.group(1).lower() if match else None


def page_title(html: str) -> Optional[str]:
    """Titre de l'onglet, suffixe du site retiré (``… - Torrent sur Cpasbien``)."""
    tree = LexborHTMLParser(html)
    node = tree.css_first("title")
    if node is None:
        return None
    title = " ".join(node.text(strip=True).split())
    title = _TITLE_SUFFIX.sub("", title).strip()
    return title or None


def build_magnet(info_hash: str, name: str) -> str:
    """Aimant minimal à partir d'un info-hash hexadécimal de 40 caractères."""
    return f"magnet:?xt=urn:btih:{info_hash}&dn={quote(name, safe='')}"


def to_int(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    match = re.search(r"\d+", text)
    return int(match.group(0)) if match else None


class ScrapedTorrentSource(BaseSource):
    """Recherche HTTP + parsing + enrichissement borné des fiches."""

    kind = "torrent"
    base_url = ""
    # Intervalle minimal entre deux requêtes HTTP (secondes). Zéro = aucun.
    min_interval = 0.0
    detail_limit = 6

    def __init__(
        self,
        registry: SourceRegistry,
        client: Optional[httpx.Client] = None,
        *,
        configured: bool = False,
        min_interval: Optional[float] = None,
        detail_limit: Optional[int] = None,
    ) -> None:
        super().__init__(registry)
        self._client = client or httpx.Client(
            headers=DEFAULT_HEADERS, timeout=15.0, follow_redirects=True
        )
        self._owns_client = client is None
        if min_interval is not None:
            self.min_interval = min_interval
        if detail_limit is not None:
            self.detail_limit = detail_limit
        self._throttle_lock = threading.Lock()
        self._last_request = 0.0
        registry.get(self.name).configured = configured

    # --- HTTP ---------------------------------------------------------
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, str]] = None,
        data: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        url = path if path.startswith("http") else self.base_url + path
        # L'attente se fait sous le verrou : deux recherches simultanées ne
        # peuvent pas partir à la même seconde et déclencher le rate-limit.
        with self._throttle_lock:
            if self.min_interval > 0:
                wait = self.min_interval - (time.monotonic() - self._last_request)
                if wait > 0:
                    time.sleep(wait)
            self._last_request = time.monotonic()
        kwargs: dict[str, Any] = {"params": params, "data": data}
        if timeout is not None:
            kwargs["timeout"] = timeout
        try:
            response = self._client.request(method, url, **kwargs)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                raise RateLimited(
                    f"HTTP 429 (rate-limit) sur {self.name} : "
                    "réessayez dans quelques minutes"
                ) from exc
            raise
        return response

    def _get(
        self,
        path: str,
        params: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        return self._request("GET", path, params=params, timeout=timeout)

    def _post(
        self,
        path: str,
        data: dict[str, str],
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        return self._request("POST", path, data=data, timeout=timeout)

    # --- Parseurs, à implémenter par site -----------------------------
    def parse_search(self, html: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        raise NotImplementedError

    def search_request(self, query: str, filters: dict[str, Any]) -> httpx.Response:
        raise NotImplementedError

    # --- Pipeline -----------------------------------------------------
    def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
        if not query.strip():
            return []
        response = self.search_request(query, filters)
        raw_items = [
            item
            for item in self.parse_search(response.text)
            if item.get("title") and item.get("page_url")
        ][: self.detail_limit]
        # Les fiches sont lues séquentiellement, sous le même étranglement :
        # interroger douze fiches d'un coup attirerait un 429 sur cpasbien.
        for item in raw_items:
            self._enrich_item(item)
        return [self._to_result(item) for item in raw_items]

    def _enrich_item(self, item: dict[str, Any]) -> None:
        """Fusionne la fiche dans le résultat de recherche, sans la casser.

        Le titre du résultat reste le libellé de la page de recherche : c'est
        le nom de release (``Stranger.Things.S05.MULTi…``), alors que la fiche
        cpasbien le réécrit en français (``Stranger Things Saison 5 …``). Le
        titre de fiche est tout de même extrait par ``parse_detail``.
        """
        try:
            response = self._get(item["page_url"])
            detail = self.parse_detail(response.text, item["page_url"])
        except Exception:  # noqa: BLE001 - une fiche cassée n'annule pas la recherche
            return
        if not detail:
            return
        for field in (
            "size",
            "seeders",
            "leechers",
            "quality",
            "language",
            "magnet",
            "info_hash",
        ):
            if detail.get(field) is not None:
                item[field] = detail[field]

    def _to_result(self, item: dict[str, Any]) -> Result:
        raise NotImplementedError

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # --- Vivacité -----------------------------------------------------
    def probe(self, query: str = "matrix", timeout: Optional[float] = None) -> ProbeResult:
        """Sonde légère : une page de recherche, sans lecture de fiches."""
        started = time.monotonic()
        try:
            items = self.parse_search(self.search_request(query, {}).text)
        except Exception as exc:  # noqa: BLE001 - une sonde ne lève jamais
            status, message = classify_probe_error(exc)
            return ProbeResult(status, int((time.monotonic() - started) * 1000), message)
        latency = int((time.monotonic() - started) * 1000)
        if not items:
            return ProbeResult(
                STATUS_DEGRADED,
                latency,
                f"HTTP 200 mais 0 résultat pour {query!r}",
                result_count=0,
            )
        return ProbeResult(
            STATUS_OK,
            latency,
            f"{len(items)} résultat(s) pour {query!r}",
            result_count=len(items),
        )


def result_from_item(
    *,
    source: str,
    title: str,
    page_url: str,
    size: Optional[int] = None,
    seeders: Optional[int] = None,
    leechers: Optional[int] = None,
    magnet: Optional[str] = None,
    info_hash: Optional[str] = None,
) -> Result:
    """Fabrique un ``Result`` torrent cohérent entre les deux sites.

    ``url`` porte l'aimant quand il existe : c'est ce que qBittorrent consomme
    par ``/api/grab``. À défaut, il porte la fiche, marquée par ``page_url``.
    """
    return Result(
        title=title,
        source=source,
        kind="torrent",
        size=size,
        seeders=seeders,
        leechers=leechers,
        quality=detect_quality(title),
        language=detect_language(title),
        url=magnet or page_url,
        page_url=page_url,
        magnet=magnet,
        info_hash=info_hash,
    )
