"""Source Prowlarr : recherche via GET /api/v1/search."""

from __future__ import annotations

import re
import time
from typing import Any

from app.clients.prowlarr import ProwlarrClient
from app.models import Result, detect_language, info_hash_from_magnet
from app.sources.base import (
    STATUS_DEGRADED,
    STATUS_ERROR,
    STATUS_OK,
    BaseSource,
    ProbeResult,
    SourceRegistry,
    classify_probe_error,
)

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

    def probe(self, query: str = "matrix", timeout: float | None = None) -> ProbeResult:
        """Sonde légère : ``system/status`` puis ``health``.

        Une instance vivante sans indexeur utilisable n'est pas « ok » : les
        alertes Prowlarr (indexeur en échec, application injoignable) sont
        remontées comme la raison du statut dégradé.
        """
        started = time.monotonic()
        if self._client is None:
            return ProbeResult(STATUS_ERROR, 0, "client Prowlarr absent")
        try:
            status = self._client.status(timeout=timeout)
            issues = self._client.health(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - une sonde ne lève jamais
            verdict, message = classify_probe_error(exc)
            return ProbeResult(verdict, int((time.monotonic() - started) * 1000), message)
        latency = int((time.monotonic() - started) * 1000)
        version = str(status.get("version") or "?").strip() or "?"
        if issues:
            first = str((issues[0] or {}).get("message") or "").strip()
            suffix = f" — {first}" if first else ""
            return ProbeResult(
                STATUS_DEGRADED,
                latency,
                f"{len(issues)} alerte(s) Prowlarr{suffix}",
            )
        return ProbeResult(STATUS_OK, latency, f"Prowlarr {version}")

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
