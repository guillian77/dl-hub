"""Source « plugins qBittorrent » : recherche via l'API de qBittorrent."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any

from app.clients.qbittorrent import QbitClient
from app.models import Result, detect_language, info_hash_from_magnet
from app.sources.base import (
    STATUS_DEGRADED,
    STATUS_ERROR,
    STATUS_OK,
    BaseSource,
    ProbeResult,
    SourceRegistry,
    SourceState,
    classify_probe_error,
)

_QUALITY = re.compile(r"\b(2160p|1080p|720p|480p|4k|bluray|web-?dl|webrip|hdtv)\b", re.IGNORECASE)

# Lignes de diagnostic que qBittorrent insère lui-même dans
# ``/api/v2/search/results`` quand un plugin échoue (issue #38). Elles portent
# ``fileSize``/``nbSeeders`` négatifs et ne sont pas des torrents.
_DIAGNOSTIC_TITLE = re.compile(
    r"(?:"
    r"^jackett\b"
    r"|\bapi key error\b"
    r"|\bplugin error\b"
    r"|\bno results? (?:returned|found)\b"
    r"|\b(?:search )?(?:engine|plugin) (?:failed|is not working)\b"
    r"|right-click this row"
    r"|^error\b"
    r")",
    re.IGNORECASE,
)

_HTTP_URL = re.compile(r"^https?://", re.IGNORECASE)


def _quality(title: str) -> str | None:
    match = _QUALITY.search(title)
    return match.group(1).lower() if match else None


def is_diagnostic_row(item: dict[str, Any]) -> bool:
    """Vrai si l'entrée brute est un message d'erreur de plugin, pas un torrent.

    Trois signatures, dont chacune suffit sur les lignes réellement observées :

    - ``fileSize`` ou ``nbSeeders`` négatifs (qBittorrent met ``-1``) ;
    - titre connu d'un message d'erreur (Jackett sans clé d'API, plugin cassé) ;
    - ni aimant ni info-hash *et* pas de lien de fichier http(s) : il ne reste
      alors rien de grabbable, donc ce n'est pas un résultat.

    Le critère « ni aimant ni info-hash » n'est volontairement pas suffisant
    seul : un plugin réel (limetorrents) rend une page HTML sans aimant, et un
    filtre littéral supprimerait tous ses résultats.
    """
    size = _to_int(item.get("fileSize"))
    if size is not None and size < 0:
        return True
    seeders = _to_int(item.get("nbSeeders"))
    if seeders is not None and seeders < 0:
        return True
    title = (item.get("fileName") or "").strip()
    if title and _DIAGNOSTIC_TITLE.search(title):
        return True
    magnet = (item.get("fileUrl") or "").strip().startswith("magnet:")
    # L'API n'expose pas d'info-hash ; le champ est lu s'il apparaît un jour.
    info_hash = str(item.get("infoHash") or "").strip()
    if not magnet and not info_hash:
        # Sans aimant ni hash, seule l'URL de fichier peut encore prouver qu'un
        # lien existe. Sinon, la ligne n'est qu'un déchet de diagnostic.
        if not _HTTP_URL.match((item.get("fileUrl") or "").strip()):
            return True
    return False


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

    def probe(self, query: str = "matrix", timeout: float | None = None) -> ProbeResult:
        """Sonde légère : lit la liste des plugins, sans lancer de recherche.

        Une recherche qBittorrent dure ~20 s et sollicite tous les plugins ;
        ``GET /search/plugins`` prouve au contraire en un appel que la WebAPI
        répond et qu'au moins un moteur est utilisable.
        """
        started = time.monotonic()
        if self._client is None:
            return ProbeResult(STATUS_ERROR, 0, "client qBittorrent absent")
        try:
            plugins = self._client.search_plugins(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - une sonde ne lève jamais
            status, message = classify_probe_error(exc)
            return ProbeResult(status, int((time.monotonic() - started) * 1000), message)
        latency = int((time.monotonic() - started) * 1000)
        enabled = [plugin for plugin in plugins if plugin.get("enabled")]
        if not plugins:
            return ProbeResult(
                STATUS_DEGRADED, latency, "aucun plugin de recherche installé"
            )
        if not enabled:
            return ProbeResult(
                STATUS_DEGRADED,
                latency,
                f"aucun plugin activé ({len(plugins)} installé(s))",
            )
        return ProbeResult(
            STATUS_OK,
            latency,
            f"{len(enabled)} plugin(s) actif(s) sur {len(plugins)}",
        )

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
        # Une ligne de diagnostic de plugin n'est jamais un résultat grabbable.
        if is_diagnostic_row(item):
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
