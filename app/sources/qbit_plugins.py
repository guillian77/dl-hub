"""Source « plugins qBittorrent » : recherche via l'API de qBittorrent."""

from __future__ import annotations

import re
from typing import Any

from app.clients.qbittorrent import QbitClient
from app.models import Result, detect_language, info_hash_from_magnet
from app.sources.base import BaseSource, SourceRegistry, SourceState

_QUALITY = re.compile(r"\b(2160p|1080p|720p|480p|4k|bluray|web-?dl|webrip|hdtv)\b", re.IGNORECASE)


def _quality(title: str) -> str | None:
    match = _QUALITY.search(title)
    return match.group(1).lower() if match else None


class QbitPluginsSource(BaseSource):
    name = "qbit_plugins"
    kind = "torrent"

    def __init__(
        self,
        registry: SourceRegistry,
        client: QbitClient | None,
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
        title = (item.get("fileName") or item.get("file_name") or "").strip()
        if not title:
            return None
        file_url = (item.get("fileUrl") or "").strip()
        site_url = (item.get("siteUrl") or "").strip()
        magnet = file_url if file_url.startswith("magnet:") else None
        url = file_url or site_url
        if not url:
            return None
        size = item.get("size")
        seeds = item.get("seeds", item.get("seeders"))
        leechs = item.get("leechs", item.get("leechers"))
        published = item.get("pubDate") or item.get("published_at")
        try:
            size = int(size) if size is not None else None
        except (TypeError, ValueError):
            size = None
        return Result(
            title=title,
            source=QbitPluginsSource.name,
            kind="torrent",
            size=size,
            seeders=_to_int(seeds),
            leechers=_to_int(leechs),
            quality=_quality(title),
            language=detect_language(title),
            url=url,
            magnet=magnet,
            info_hash=info_hash_from_magnet(magnet),
            published_at=str(published) if published else None,
        )


def _to_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
