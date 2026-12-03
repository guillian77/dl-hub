"""Routeur torrent : envoi d'un résultat vers qBittorrent."""

from __future__ import annotations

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
        url = result.magnet or result.url
        if not url:
            raise RouteError("résultat sans aimant ni URL de torrent")
        self._client.add_torrent(url, savepath=self.savepath, category=self.category)
        return {
            "target": self.name,
            "savepath": self.savepath,
            "category": self.category,
            "url": url,
        }
