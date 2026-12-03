"""Source Prowlarr : recherche via GET /api/v1/search."""

from __future__ import annotations

import re
from typing import Any

from app.clients.prowlarr import ProwlarrClient
from app.models import Result, detect_language, info_hash_from_magnet
from app.sources.base import BaseSource, SourceRegistry

_QUALITY = re.compile(r"\b(2160p|1080p|720p|480p|4k|bluray|web-?dl|webrip|hdtv)\b", re.IGNORECASE)


def _quality(title: str) -> str | None:
    match = _QUALITY.search(title)
    return match.group(1).lower() if match else None


class ProwlarrSource(BaseSource):
    name = "prowlarr"
    kind = "torrent"

    def __init__(
        self,
        registry: SourceRegistry,
        client: ProwlarrClient | None,
        *,
        configured: bool = False,
    ) -> None:
        super().__init__(registry)
        self._client = client
        registry.get(self.name).configured = configured

    def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
        if self._client is None:
            return []
        raw_results = self._client.search(query)
        results: list[Result] = []
        for item in raw_results:
            result = self._to_result(item)
            if result is not None:
                results.append(result)
        return results

    @staticmethod
    def _to_result(item: dict[str, Any]) -> Result | None:
        title = (item.get("title") or "").strip()
        if not title:
            return None
        magnet = (item.get("magnetUrl") or "").strip() or None
        download_url = (item.get("downloadUrl") or "").strip()
        info_hash = (item.get("infoHash") or "").strip().lower() or None
        if not info_hash:
            info_hash = info_hash_from_magnet(magnet)
        url = magnet or download_url or (item.get("guid") or "")
        if not url:
            return None
        size = item.get("size")
        try:
            size = int(size) if size is not None else None
        except (TypeError, ValueError):
            size = None
        published = item.get("publishDate") or item.get("published_at")
        return Result(
            title=title,
            source=ProwlarrSource.name,
            kind="torrent",
            size=size,
            seeders=_to_int(item.get("seeders")),
            leechers=_to_int(item.get("leechers")),
            quality=_quality(title),
            language=detect_language(title),
            url=url,
            magnet=magnet,
            info_hash=info_hash,
            published_at=str(published) if published else None,
        )


def _to_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
