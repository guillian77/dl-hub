"""Source « plugins qBittorrent » : recherche via l'API de qBittorrent."""

from __future__ import annotations

import re
from datetime import datetime, timezone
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
        """Mappe un résultat brut de ``/api/v2/search/results``.

        Champs réels de l'API qBittorrent : ``fileName``, ``fileSize``,
        ``nbSeeders``, ``nbLeechers``, ``descrLink``, ``pubDate`` (epoch
        secondes) et ``engineName`` (nom du plugin, conservé comme provenance).
        """
        title = (item.get("fileName") or "").strip()
        if not title:
            return None
        file_url = (item.get("fileUrl") or "").strip()
        descr_link = (item.get("descrLink") or "").strip()
        site_url = (item.get("siteUrl") or "").strip()
        magnet = file_url if file_url.startswith("magnet:") else None
        # descrLink est la page du résultat, celle que le plugin sait résoudre.
        url = descr_link or file_url or site_url
        if not url:
            return None
        published = _epoch_to_iso(item.get("pubDate"))
        return Result(
            title=title,
            source=QbitPluginsSource.name,
            kind="torrent",
            size=_to_int(item.get("fileSize")),
            seeders=_to_int(item.get("nbSeeders")),
            leechers=_to_int(item.get("nbLeechers")),
            quality=_quality(title),
            language=detect_language(title),
            url=url,
            magnet=magnet,
            info_hash=info_hash_from_magnet(magnet),
            published_at=published,
            engine=(item.get("engineName") or "").strip() or None,
        )


def _epoch_to_iso(value: Any) -> str | None:
    """Convertit un horodatage epoch en secondes en ISO 8601 UTC."""
    if value is None:
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        text = str(value).strip()
        return text or None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _to_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
