"""Socle commun des parseurs DDL (sites français).

Aucun navigateur headless : les pages sont récupérées en HTTP puis analysées
avec selectolax/lexbor. Chaque site expose ``parse_search`` et ``parse_detail``
en fonctions pures, testables hors réseau sur des fixtures HTML.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlparse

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

_QUALITY = re.compile(
    r"\b(BLURAY|BLU-RAY|BDRIP|BRRIP|DVDRIP|HDRIP|HDLIGHT|WEB-?DL|WEBRIP|HDTV|"
    r"2160P|1080P|720P|480P|4K|UHD)\b",
    re.IGNORECASE,
)
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(K|M|G|T)O\b", re.IGNORECASE)
_SIZE_FACTORS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_FRENCH_MONTHS = {
    "janvier": 1,
    "fevrier": 2,
    "février": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "aout": 8,
    "août": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "decembre": 12,
    "décembre": 12,
}
_DATE_FR = re.compile(
    r"(\d{1,2})\s+([A-Za-zéûôà]+)\s+(\d{4})", re.IGNORECASE
)
# Fiches films ET séries : ``?p=film&id=…`` / ``?p=serie&id=…``.
_DETAIL_HREF = re.compile(r"[?&]p=(?:film|serie)&id=", re.IGNORECASE)


@dataclass
class DdlItem:
    """Un résultat de page de recherche, avant enrichissement éventuel."""

    title: str
    page_url: str
    size: Optional[int] = None
    language: Optional[str] = None
    quality: Optional[str] = None
    published_at: Optional[str] = None
    download_url: Optional[str] = None


def parse_size(text: Optional[str]) -> Optional[int]:
    """Convertit ``700 Mo`` / ``1,4 Go`` en octets (base 1024)."""
    if not text:
        return None
    match = _SIZE.search(text)
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    return int(value * _SIZE_FACTORS[match.group(2).upper()])


def parse_date_fr(text: Optional[str]) -> Optional[str]:
    """Convertit ``29 janvier 2018`` en date ISO 8601 UTC."""
    if not text:
        return None
    match = _DATE_FR.search(text)
    if not match:
        return None
    month = _FRENCH_MONTHS.get(match.group(2).lower())
    if not month:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1))).isoformat()
    except ValueError:
        return None


def detect_quality(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    match = _QUALITY.search(text.upper())
    return match.group(1).lower() if match else None


def detect_language_fr(text: Optional[str]) -> Optional[str]:
    """Langue à partir des tags français d'une fiche (``MULTI (TRUEFRENCH)``)."""
    if not text:
        return None
    language = detect_language(text)
    if language:
        return language
    upper = text.upper()
    if "VOSTFR" in upper:
        return "fr"
    # ``VF`` seul (badge de fiche ou de carte) vaut français, comme VFF/VFQ.
    if re.search(r"\bVF(?:F|Q)?\b", upper):
        return "fr"
    if "MULTI" in upper:
        return "fr"
    return None


def is_ddl_detail_href(href: Optional[str]) -> bool:
    """Vrai pour une fiche de film ou de série (``p=film|serie&id=``)."""
    return bool(href and _DETAIL_HREF.search(href))


class DdlSource(BaseSource):
    """Classe de base : recherche HTTP, parsing, enrichissement borné."""

    kind = "ddl"
    base_url = ""
    search_path = "/"
    # Première section historique, conservée pour les sources simples et la sonde.
    search_params: dict[str, str] = {"p": "films", "search": "{query}"}
    # Toutes les sections interrogées : films ET séries. Un même parseur traite
    # les deux, les résultats sont fusionnés sans doublon par ``_search``.
    search_sections: tuple[dict[str, str], ...] = (
        {"p": "films", "search": "{query}"},
        {"p": "series", "search": "{query}"},
    )
    detail_limit = 6

    def __init__(
        self,
        registry: SourceRegistry,
        client: Optional[httpx.Client] = None,
        *,
        configured: bool = False,
        detail_limit: Optional[int] = None,
    ) -> None:
        super().__init__(registry)
        self._client = client or httpx.Client(
            headers=DEFAULT_HEADERS, timeout=15.0, follow_redirects=True
        )
        self._owns_client = client is None
        if detail_limit is not None:
            self.detail_limit = detail_limit
        registry.get(self.name).configured = configured

    # --- HTTP ---------------------------------------------------------
    def _get(
        self,
        path: str,
        params: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        url = path if path.startswith("http") else self.base_url + path
        # ``timeout`` n'est passé que s'il est fourni : les doubles de test et
        # les clients restreints gardent leur signature d'origine.
        kwargs: dict[str, Any] = {"params": params}
        if timeout is not None:
            kwargs["timeout"] = timeout
        response = self._client.get(url, **kwargs)
        response.raise_for_status()
        return response

    # --- Parseurs, à implémenter par site -----------------------------
    def parse_search(self, html: str) -> list[DdlItem]:
        raise NotImplementedError

    def refine_items(self, items: list[DdlItem], query: str) -> list[DdlItem]:
        """Filtre optionnel après parsing (pertinence d'une recherche)."""
        return items

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:
        raise NotImplementedError

    # --- Pipeline -----------------------------------------------------
    def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
        if not query.strip():
            return []
        batches: list[list[DdlItem]] = []
        errors: list[Exception] = []
        for template in self.search_sections:
            params = {key: value.format(query=query) for key, value in template.items()}
            try:
                response = self._get(self.search_path, params=params)
            except Exception as exc:  # noqa: BLE001 - une section en panne n'annule pas l'autre
                errors.append(exc)
                batches.append([])
                continue
            batches.append(self.refine_items(self.parse_search(response.text), query))
        if errors and len(errors) == len(self.search_sections):
            raise errors[0]

        # Fusion en tourniquet : films puis séries, sans doublon de fiche. Une
        # section qui rend beaucoup de résultats ne peut pas affamer l'autre.
        items: list[DdlItem] = []
        seen: set[str] = set()
        depth = max((len(batch) for batch in batches), default=0)
        for index in range(depth):
            for batch in batches:
                if index >= len(batch):
                    continue
                item = batch[index]
                if not item.title or not item.page_url:
                    continue
                key = item.page_url.rstrip("/")
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
                if len(items) >= 12:
                    break
            if len(items) >= 12:
                break
        items = self.enrich(items)
        return [
            Result(
                title=item.title,
                source=self.name,
                kind="ddl",
                size=item.size,
                language=item.language,
                quality=item.quality,
                # ``url`` ne porte que le lien de téléchargement réel : une
                # fiche non enrichie (ou dont la fiche n'expose pas dl-protect)
                # n'a pas d'URL grabbable, et ``/grab`` la refusera. La page
                # d'origine reste disponible dans ``page_url``.
                url=item.download_url or "",
                page_url=item.page_url,
                published_at=item.published_at,
            )
            for item in items
        ]

    def enrich(self, items: list[DdlItem]) -> list[DdlItem]:
        """Complète taille/langue/lien direct en lisant la fiche.

        Les fiches sont lues en parallèle et bornées à ``detail_limit`` pour
        garder un temps de réponse acceptable. Une fiche en échec est ignorée :
        le résultat de recherche reste utilisable avec son URL de page.
        """
        targets = [index for index, item in enumerate(items) if not item.download_url]
        targets = targets[: self.detail_limit]
        if not targets:
            return items

        def fetch(index: int) -> tuple[int, dict[str, Any]]:
            item = items[index]
            try:
                response = self._get(item.page_url)
                return index, self.parse_detail(response.text, item.page_url)
            except Exception:  # noqa: BLE001 - une fiche cassée ne casse pas la recherche
                return index, {}

        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            for index, detail in pool.map(fetch, targets):
                if not detail:
                    continue
                items[index] = replace(
                    items[index],
                    download_url=detail.get("download_url") or items[index].download_url,
                    size=detail.get("size") or items[index].size,
                    language=detail.get("language") or items[index].language,
                    quality=detail.get("quality") or items[index].quality,
                    published_at=detail.get("published_at") or items[index].published_at,
                )
        return items

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # --- Vivacité -----------------------------------------------------
    def probe(self, query: str = "matrix", timeout: Optional[float] = None) -> ProbeResult:
        """Sonde légère : une page de recherche, sans lecture de fiches.

        Trois issues distinctes, volontairement séparées :
        - ``ok`` : la page répond et le parseur extrait des résultats ;
        - ``degraded`` : la page répond (200 ou 403 Cloudflare) mais la
          recherche ne rend rien → le site est vivant, le parseur ou le site
          a changé ;
        - ``error`` : injoignable (DNS, TLS, délai, connexion refusée).
        """
        started = time.monotonic()
        params = {key: value.format(query=query) for key, value in self.search_params.items()}
        try:
            response = self._get(self.search_path, params=params, timeout=timeout)
            items = self.parse_search(response.text)
        except Exception as exc:  # noqa: BLE001 - une sonde ne lève jamais
            status, message = classify_probe_error(exc)
            return ProbeResult(status, int((time.monotonic() - started) * 1000), message)
        latency = int((time.monotonic() - started) * 1000)
        if not items:
            return ProbeResult(
                STATUS_DEGRADED,
                latency,
                f"HTTP {response.status_code} mais 0 résultat pour {query!r}",
                result_count=0,
            )
        return ProbeResult(
            STATUS_OK,
            latency,
            f"{len(items)} résultat(s) pour {query!r}",
            result_count=len(items),
        )


DDL_PAGE_HOST_TOKENS = (
    "zone-telechargement.",
    "extreme-down.",
    "annuaire-telechargement.",
    "wawacity.",
    "zone-annuaire.",
)


def is_ddl_page_url(url: Optional[str]) -> bool:
    """Vrai si l'URL pointe une fiche de site DDL, jamais un lien de téléchargement.

    Les liens réels passent par ``dl-protect.link`` ; une URL sur le domaine
    d'un site DDL est une page HTML et ne doit jamais être envoyée à
    JDownloader comme si c'était un fichier.
    """
    if not url:
        return False
    host = (urlparse(url.strip()).netloc or "").lower()
    return any(token in host for token in DDL_PAGE_HOST_TOKENS)


def first_download_link(html: str) -> Optional[str]:
    """Premier lien dl-protect réel (les liens premium ``rqts-url`` sont exclus)."""
    tree = LexborHTMLParser(html)
    for node in tree.css("a[href]"):
        href = (node.attributes.get("href") or "").strip()
        if "dl-protect.link/" in href and "rqts-url" not in href:
            return href
    return None
