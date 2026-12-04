"""Routeurs : torrent vers qBittorrent, DDL vers JDownloader."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse
from typing import Any, Optional

from app.clients.jdownloader import JDownloaderClient, JDownloaderNotConsumed
from app.clients.qbittorrent import QbitClient
from app.models import Result


class RouteError(RuntimeError):
    """Le résultat ne peut pas être routé vers un downloader."""


class TorrentRouter:
    name = "qbittorrent"

    def __init__(
        self,
        client: QbitClient,
        *,
        savepath: str = "",
        category: str = "dl-hub",
    ) -> None:
        self._client = client
        self.savepath = savepath
        self.category = category

    def grab(self, result: Result) -> dict[str, str]:
        if result.kind != "torrent":
            raise RouteError(f"kind non torrent: {result.kind}")

        # 1) Aimant : identique quelle que soit la source.
        if result.magnet or result.url.lower().startswith("magnet:"):
            url = result.magnet or result.url
            torrent = self._client.add_torrent(
                url, savepath=self.savepath, category=self.category
            )
            return self._response(url, torrent)

        url = result.url
        if not url:
            raise RouteError("résultat sans aimant ni URL de torrent")

        # 2) Fichier .torrent direct : endpoint standard.
        if _is_torrent_file(url):
            torrent = self._client.add_torrent(
                url, savepath=self.savepath, category=self.category
            )
            return self._response(url, torrent)

        # 3) Résultat de plugin qBittorrent : l'URL est une page HTML que seul
        #    le plugin sait résoudre. On passe par search/downloadTorrent,
        #    puis on applique catégorie/dossier (l'endpoint ne les accepte
        #    pas) et on rend les valeurs réellement constatées.
        if result.source == "qbit_plugins" and result.engine:
            torrent = self._client.download_torrent(
                url,
                result.engine,
                savepath=self.savepath or None,
                category=self.category or None,
            )
            return self._response(url, torrent)

        # 4) Tout le reste est refusé explicitement : jamais d'envoi silencieux
        #    d'une page HTML à torrents/add (qui échouerait côté qBittorrent).
        raise RouteError(
            "URL non routable : ni magnet:, ni .torrent, ni rattachée à un "
            f"plugin qBittorrent connu (source={result.source}, url={url})"
        )

    def _response(self, url: str, torrent: Optional[dict[str, Any]] = None) -> dict[str, str]:
        return {
            "target": self.name,
            "savepath": str(torrent.get("save_path") or "") if torrent else self.savepath,
            "category": str(torrent.get("category") or "") if torrent else self.category,
            "url": url,
            "hash": str(torrent.get("hash") or "") if torrent else "",
        }


def _is_torrent_file(url: str) -> bool:
    """Vrai si l'URL pointe vers un fichier .torrent (query string ignorée)."""
    return urlparse(url).path.lower().endswith(".torrent")


class DdlRouter:
    """Envoi d'un lien DDL dans JDownloader via le dossier surveillé."""

    name = "jdownloader"

    def __init__(
        self,
        client: JDownloaderClient,
        *,
        consume_timeout: Optional[float] = None,
    ) -> None:
        self._client = client
        self.consume_timeout = client.consume_timeout if consume_timeout is None else consume_timeout

    @property
    def configured(self) -> bool:
        return self._client.configured

    def grab(
        self,
        url: str,
        *,
        package_name: str = "",
        comment: str = "dl-hub",
        consume_timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        torrent_path = self._client.enqueue(url, package_name=package_name, comment=comment)
        timeout = self.consume_timeout if consume_timeout is None else consume_timeout
        consumed = self._client.wait_consumed(torrent_path, timeout=timeout)
        if not consumed:
            raise JDownloaderNotConsumed(
                f"{torrent_path.name} toujours présent après {timeout:g} s : "
                "JDownloader ne l'a pas consommé (dossier non surveillé ?)"
            )
        return {
            "target": self.name,
            "path": str(torrent_path),
            "packageName": package_name,
            "url": url,
        }

    def grab_result(self, result: Result, *, consume_timeout: Optional[float] = None) -> dict[str, Any]:
        if result.kind != "ddl":
            raise RouteError(f"kind non ddl: {result.kind}")
        if not result.url:
            raise RouteError("résultat DDL sans URL")
        return self.grab(
            result.url,
            package_name=result.title,
            comment=f"dl-hub {result.result_id}",
            consume_timeout=consume_timeout,
        )

