"""Modèles normalisés partagés par les sources, le routeur et l'API."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse

from pydantic import BaseModel, Field

_MAGNET_HASH = re.compile(r"urn:btih:([A-Za-z0-9]+)", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_HEX_HASH = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)
_BASE32_HASH = re.compile(r"^[a-z2-7]{32}$", re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_title(title: str) -> str:
    """Clé de dédoublonnage de repli quand aucun info-hash n'est disponible."""
    return _NON_ALNUM.sub(" ", title.lower()).strip()


def normalize_url(url: Optional[str]) -> Optional[str]:
    """URL normalisée (schéma/hôte en minuscules, sans barre finale ni fragment)."""
    if not url:
        return None
    raw = url.strip()
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.lower() or None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"


_TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "ref", "source")


def normalize_download_url(url: Optional[str]) -> Optional[str]:
    """Clé d'anti-doublon DDL : URL canonique, paramètres de traçage retirés.

    Contrairement à :func:`normalize_url`, la query string est conservée (les
    fiches DDL françaises utilisent ``?p=film&id=...``). Seuls les paramètres
    de traçage, le fragment et la casse du schéma/hôte sont neutralisés ; les
    paramètres restants sont triés pour rendre l'ordre indifférent.
    """
    if not url:
        return None
    raw = url.strip()
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.lower() or None
    query = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in _TRACKING_PARAMS:
            continue
        query.append((key, value))
    query.sort()
    path = parsed.path.rstrip("/") or "/"
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    if query:
        normalized += "?" + urlencode(query)
    return normalized


def canonical_info_hash(value: Optional[str]) -> Optional[str]:
    """Normalise un info-hash en hexadécimal minuscule (40 caractères).

    qBittorrent manipule deux formats équivalents : hexadécimal (40 caractères)
    et base32 (32 caractères, sans remplissage). Les deux doivent produire la
    même clé de dédoublonnage.
    """
    if not value:
        return None
    raw = value.strip()
    if raw.lower().startswith("urn:btih:"):
        raw = raw[len("urn:btih:") :]
    if not raw:
        return None
    if _HEX_HASH.match(raw):
        return raw.lower()
    if _BASE32_HASH.match(raw):
        try:
            return base64.b32decode(raw.upper()).hex()
        except (binascii.Error, ValueError):
            return raw.lower()
    return raw.lower()


def info_hash_from_magnet(magnet: Optional[str]) -> Optional[str]:
    if not magnet:
        return None
    match = _MAGNET_HASH.search(magnet)
    return canonical_info_hash(match.group(1)) if match else None


def detect_language(title: str) -> Optional[str]:
    """Détection grossière de la langue à partir des tags de release."""
    upper = title.upper()
    fr_tags = ("FRENCH", "TRUEFRENCH", "VFF", "VFQ", "VOSTFR", " MULTI", "MULTI ")
    en_tags = ("ENGLISH", "ENG", "VO ")
    if any(tag in upper for tag in fr_tags):
        return "fr"
    if any(tag in upper for tag in en_tags):
        return "en"
    return None


class Result(BaseModel):
    """Résultat normalisé, identique quelle que soit la source."""

    result_id: str = ""
    title: str
    source: str
    kind: str = "torrent"
    size: Optional[int] = None
    seeders: Optional[int] = None
    leechers: Optional[int] = None
    quality: Optional[str] = None
    language: Optional[str] = None
    url: str = ""
    page_url: Optional[str] = None
    magnet: Optional[str] = None
    info_hash: Optional[str] = None
    published_at: Optional[str] = None
    engine: Optional[str] = None

    def model_post_init(self, __context) -> None:  # type: ignore[override]
        if not self.info_hash:
            self.info_hash = info_hash_from_magnet(self.magnet)
        self.info_hash = canonical_info_hash(self.info_hash)
        if not self.result_id:
            self.result_id = self.compute_result_id()

    def compute_result_id(self) -> str:
        if self.info_hash:
            key = f"hash:{self.info_hash.lower()}"
        elif self.magnet:
            key = f"magnet:{self.magnet}"
        else:
            # Un résultat DDL sans lien direct garde la fiche d'origine comme
            # identité : deux sites peuvent partager un titre, pas une page.
            key = (
                f"url:{self.source}:{self.url or self.page_url or normalize_title(self.title)}"
            )
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]

    @property
    def dedupe_key(self) -> str:
        if self.info_hash:
            return f"hash:{canonical_info_hash(self.info_hash)}"
        return f"title:{normalize_title(self.title)}"


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    kind: Optional[str] = None
    min_seeders: Optional[int] = None
    max_size_gb: Optional[float] = None
    lang: Optional[str] = None
    # Filtre de catégorie propre aux sources scrapées : « series », « films »,
    # « 1080p »… Une valeur non reconnue par une source est ignorée par elle.
    category: Optional[str] = None


class GrabRequest(BaseModel):
    result_id: str = ""
    url: Optional[str] = None
    target: Optional[str] = None


class GrabResponse(BaseModel):
    status: str
    result_id: str
    title: Optional[str] = None
    kind: Optional[str] = None
    info_hash: Optional[str] = None
    target: Optional[str] = None
    added_at: Optional[str] = None
    path: Optional[str] = None
    message: Optional[str] = None
