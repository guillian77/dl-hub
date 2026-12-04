"""Client minimal de l'API web qBittorrent (recherche et ajout de torrents)."""

from __future__ import annotations

import time
from typing import Any, Optional

import httpx


class QbitError(RuntimeError):
    """Erreur générique côté qBittorrent."""


class QbitAuthError(QbitError):
    """Identifiants qBittorrent refusés."""


class QbitClient:
    """Session HTTP qBittorrent avec cookie SID persisté.

    L'API qBittorrent s'authentifie par cookie de session : ``POST
    /api/v2/auth/login`` renvoie ``Ok.`` et pose le cookie ``SID``, réutilisé
    ensuite pour tous les appels.
    """

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = 10.0,
        transport: Optional[httpx.BaseTransport] = None,
        add_timeout: float = 15.0,
        poll_interval: float = 0.25,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._add_timeout = add_timeout
        self._poll_interval = poll_interval
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._logged_in = False

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "QbitClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def login(self) -> None:
        response = self._client.post(
            "/api/v2/auth/login",
            data={"username": self._username, "password": self._password},
        )
        # qBittorrent 5.x répond 204 sans corps quand l'authentification est
        # contournée pour ce sous-réseau (liste blanche d'IP) : la session est
        # déjà valide, rien à renouveler.
        if response.status_code == 204:
            self._logged_in = True
            return
        if response.status_code != 200:
            raise QbitAuthError(f"login qBittorrent: HTTP {response.status_code}")
        # qBittorrent répond « Fails. » avec un code 200 en cas de refus.
        if response.text.strip() != "Ok.":
            raise QbitAuthError("login qBittorrent refusé")
        self._logged_in = True

    def _ensure_login(self) -> None:
        if not self._logged_in:
            self.login()

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self._ensure_login()
        response = self._client.request(method, path, **kwargs)
        if response.status_code in (401, 403):
            # Cookie expiré : une seule nouvelle tentative après re-login.
            self._logged_in = False
            self.login()
            response = self._client.request(method, path, **kwargs)
        return response

    # -- recherche ---------------------------------------------------------
    def search_start(self, query: str, category: str = "all") -> int:
        response = self._request(
            "POST",
            "/api/v2/search/start",
            data={"pattern": query, "category": category, "plugins": "all"},
        )
        if response.status_code != 200:
            raise QbitError(f"search/start: HTTP {response.status_code}")
        payload = response.json()
        search_id = payload.get("id")
        if search_id is None:
            raise QbitError("search/start: réponse sans id")
        return int(search_id)

    def search_results(self, search_id: int, limit: int = 100) -> list[dict[str, Any]]:
        response = self._request(
            "GET",
            "/api/v2/search/results",
            params={"id": search_id, "limit": limit, "offset": 0},
        )
        if response.status_code != 200:
            raise QbitError(f"search/results: HTTP {response.status_code}")
        payload = response.json()
        return list(payload.get("results") or [])

    def search(
        self,
        query: str,
        *,
        poll_interval: float = 0.2,
        search_timeout: float = 20.0,
    ) -> list[dict[str, Any]]:
        """Lance une recherche puis attend la fin de l'exécution."""
        search_id = self.search_start(query)
        deadline = time.monotonic() + search_timeout
        while True:
            response = self._request(
                "GET", "/api/v2/search/results", params={"id": search_id, "limit": 100, "offset": 0}
            )
            if response.status_code != 200:
                raise QbitError(f"search/results: HTTP {response.status_code}")
            payload = response.json()
            results = list(payload.get("results") or [])
            status = payload.get("status", "Stopped")
            if status == "Stopped" or time.monotonic() >= deadline:
                return results
            time.sleep(poll_interval)

    # -- torrents ----------------------------------------------------------
    def download_torrent(
        self,
        torrent_url: str,
        plugin_name: str,
        *,
        timeout: Optional[float] = None,
        poll_interval: Optional[float] = None,
    ) -> dict[str, Any]:
        """Télécharge un résultat de plugin via l'endpoint natif de recherche.

        Sur WebAPI 2.16.2, ``fileUrl`` d'un résultat de plugin est une page
        HTML : ``torrents/add`` échouerait. ``search/downloadTorrent`` laisse
        le plugin résoudre lui-même le lien direct (paramètres ``torrentUrl``
        et ``pluginName`` ; ``url``/``plugin`` renvoient 400).

        Cet endpoint répond 200 même quand le plugin n'ajoute rien : on relève
        donc les hashes avant l'appel, puis on attend (durée bornée) qu'un
        nouveau torrent apparaisse. À défaut, on lève : un échec ne doit jamais
        être présenté comme un grab réussi.

        Retourne l'entrée ``/torrents/info`` du torrent ajouté.
        """
        wait = self._add_timeout if timeout is None else timeout
        interval = self._poll_interval if poll_interval is None else poll_interval
        before = {_hash_of(torrent) for torrent in self.torrents_info()}

        response = self._request(
            "POST",
            "/api/v2/search/downloadTorrent",
            data={"torrentUrl": torrent_url, "pluginName": plugin_name},
        )
        if response.status_code != 200:
            detail = response.text.strip()
            suffix = f": {detail}" if detail else ""
            raise QbitError(f"search/downloadTorrent: HTTP {response.status_code}{suffix}")

        return self._wait_for_new_torrents(before, wait, interval)[0]

    def _wait_for_new_torrents(
        self, before: set[str], wait: float, interval: float
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + wait
        while True:
            added = [t for t in self.torrents_info() if _hash_of(t) not in before and _hash_of(t)]
            if added:
                return added
            if time.monotonic() >= deadline:
                raise QbitError(
                    "search/downloadTorrent: aucun torrent ajouté après "
                    f"{wait:g} s (HTTP 200 mais /torrents/info inchangé)"
                )
            time.sleep(interval)

    def add_torrent(
        self,
        urls: str,
        savepath: Optional[str] = None,
        category: Optional[str] = None,
    ) -> None:
        data: dict[str, str] = {"urls": urls}
        if savepath:
            data["savepath"] = savepath
        if category:
            data["category"] = category
        response = self._request("POST", "/api/v2/torrents/add", data=data)
        if response.status_code != 200:
            raise QbitError(f"torrents/add: HTTP {response.status_code}")
        if response.text.strip() not in ("Ok.", ""):
            raise QbitError(f"torrents/add refusé: {response.text.strip()}")

    def torrents_info(self) -> list[dict[str, Any]]:
        response = self._request("GET", "/api/v2/torrents/info")
        if response.status_code != 200:
            raise QbitError(f"torrents/info: HTTP {response.status_code}")
        return list(response.json() or [])


def _hash_of(torrent: dict[str, Any]) -> str:
    return str(torrent.get("hash") or "").lower()
