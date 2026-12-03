"""Modèles normalisés partagés par les sources, le routeur et l'API."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field

_MAGNET_HASH = re.compile(r"urn:btih:([A-Za-z0-9]+)", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_title(title: str) -> str:
    """Clé de dédoublonnage de repli quand aucun info-hash n'est disponible."""
    return _NON_ALNUM.sub(" ", title.lower()).strip()


def info_hash_from_magnet(magnet: Optional[str]) -> Optional[str]:
    if not magnet:
        return None
    match = _MAGNET_HASH.search(magnet)
    return match.group(1).lower() if match else None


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
    magnet: Optional[str] = None
    info_hash: Optional[str] = None
    published_at: Optional[str] = None

    def model_post_init(self, __context) -> None:  # type: ignore[override]
        if not self.info_hash:
            self.info_hash = info_hash_from_magnet(self.magnet)
        if not self.result_id:
            self.result_id = self.compute_result_id()

    def compute_result_id(self) -> str:
        if self.info_hash:
            key = f"hash:{self.info_hash.lower()}"
        elif self.magnet:
            key = f"magnet:{self.magnet}"
        else:
            key = f"url:{self.url or normalize_title(self.title)}"
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]

    @property
    def dedupe_key(self) -> str:
        if self.info_hash:
            return f"hash:{self.info_hash.lower()}"
        return f"title:{normalize_title(self.title)}"


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    kind: Optional[str] = None
    min_seeders: Optional[int] = None
    max_size_gb: Optional[float] = None
    lang: Optional[str] = None


class GrabRequest(BaseModel):
    result_id: str
    target: Optional[str] = None


class GrabResponse(BaseModel):
    status: str
    result_id: str
    title: Optional[str] = None
    info_hash: Optional[str] = None
    target: Optional[str] = None
    added_at: Optional[str] = None
    message: Optional[str] = None
