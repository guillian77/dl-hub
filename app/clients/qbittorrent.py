"""Client minimal de l'API web qBittorrent (recherche et ajout de torrents)."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

import httpx


class QbitError(RuntimeError):
    """Erreur générique côté qBittorrent."""


class QbitNothingAdded(QbitError):
    """L'endpoint a répondu favorablement mais aucun torrent n'est apparu.

    Distinct de :class:`QbitError` pour permettre à l'appelant de tenter un
    repli (aimant extrait de la page) sans masquer les autres échecs, par
    exemple un hash ajouté dont la catégorie n'a pas pu être appliquée.
    """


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
        self._timeout = timeout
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
    def search_plugins(self, timeout: Optional[float] = None) -> list[dict[str, Any]]:
        """Liste les plugins de recherche installés (``GET /search/plugins``)."""
        response = self._request(
            "GET", "/api/v2/search/plugins", timeout=timeout or self._timeout
        )
        if response.status_code != 200:
            raise QbitError(f"search/plugins: HTTP {response.status_code}")
        return list(response.json() or [])

    def install_plugin_sources(
        self, sources: list[str], timeout: Optional[float] = None
    ) -> int:
        """Installe ou met à jour des plugins depuis des URL de fichiers ``.py``.

        C'est le seul moyen de mettre à jour un plugin tiers : qBittorrent ne
        met à jour que ses plugins officiels. Le contrat de l'API est un unique
        paramètre de formulaire ``sources``, plusieurs URL séparées par des
        virgules.

        Attention : la réponse est **200 même quand rien n'est installé** (URL
        morte, plugin invalide). Le code HTTP ne prouve donc rien ; l'appelant
        doit relire :meth:`search_plugins` pour vérifier. Retourne le code HTTP
        pour la trace, rien de plus.
        """
        cleaned = [source.strip() for source in sources if source and source.strip()]
        if not cleaned:
            raise ValueError("install_plugin_sources: liste de sources vide")
        response = self._request(
            "POST",
            "/api/v2/search/installPlugin",
            data={"sources": ",".join(cleaned)},
            timeout=timeout or self._timeout,
        )
        if response.status_code != 200:
            detail = response.text.strip()
            suffix = f": {detail}" if detail else ""
            raise QbitError(
                f"search/installPlugin: HTTP {response.status_code}{suffix}"
            )
        return response.status_code

    def app_version(self, timeout: Optional[float] = None) -> str:
        response = self._request(
            "GET", "/api/v2/app/version", timeout=timeout or self._timeout
        )
        if response.status_code != 200:
            raise QbitError(f"app/version: HTTP {response.status_code}")
        return response.text.strip()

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
        savepath: Optional[str] = None,
        category: Optional[str] = None,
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

        L'endpoint n'accepte ni catégorie ni dossier : ils sont appliqués
        ensuite via ``setCategory``/``setLocation``, puis relus dans
        ``/torrents/info`` avant de rendre la main.

        Retourne l'entrée ``/torrents/info`` du torrent ajouté, catégorie et
        ``save_path`` effectivement appliqués.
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

        added = self._wait_for_new_torrents(before, wait, interval)
        if category or savepath:
            added = self._apply_plugin_options(added, savepath, category, wait, interval)
        return added[0]

    def _wait_for_new_torrents(
        self, before: set[str], wait: float, interval: float
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + wait
        while True:
            added = [t for t in self.torrents_info() if _hash_of(t) not in before and _hash_of(t)]
            if added:
                return added
            if time.monotonic() >= deadline:
                raise QbitNothingAdded(
                    "search/downloadTorrent: aucun torrent ajouté après "
                    f"{wait:g} s (HTTP 200 mais /torrents/info inchangé)"
                )
            time.sleep(interval)

    def _apply_plugin_options(
        self,
        added: list[dict[str, Any]],
        savepath: Optional[str],
        category: Optional[str],
        wait: float,
        interval: float,
    ) -> list[dict[str, Any]]:
        hashes = "|".join(_hash_of(torrent) for torrent in added)
        if category:
            self.set_category(hashes, category)
        if savepath:
            self.set_location(hashes, savepath)
        return self._verify_applied(hashes.split("|"), savepath, category, wait, interval)

    def _verify_applied(
        self,
        hashes: list[str],
        savepath: Optional[str],
        category: Optional[str],
        wait: float,
        interval: float,
    ) -> list[dict[str, Any]]:
        """Relit ``/torrents/info`` jusqu'à voir catégorie et dossier appliqués."""
        deadline = time.monotonic() + wait
        while True:
            by_hash = {_hash_of(t): t for t in self.torrents_info()}
            selected = [by_hash[h] for h in hashes if h in by_hash]
            if len(selected) == len(hashes) and all(
                _matches(torrent, savepath, category) for torrent in selected
            ):
                return selected
            if time.monotonic() >= deadline:
                actual = [
                    {
                        "hash": _hash_of(t),
                        "category": t.get("category"),
                        "save_path": t.get("save_path"),
                    }
                    for t in selected
                ]
                raise QbitError(
                    "grab plugin : catégorie/save_path non appliqués "
                    f"(attendu category={category!r}, save_path={savepath!r} ; obtenu {actual})"
                )
            time.sleep(interval)

    def set_category(self, hashes: str, category: str) -> None:
        """Applique une catégorie, en la créant si elle n'existe pas (409)."""
        data = {"hashes": hashes, "category": category}
        response = self._request("POST", "/api/v2/torrents/setCategory", data=data)
        if response.status_code == 409:
            self.create_category(category)
            response = self._request("POST", "/api/v2/torrents/setCategory", data=data)
        if response.status_code != 200:
            detail = response.text.strip()
            suffix = f": {detail}" if detail else ""
            raise QbitError(f"torrents/setCategory: HTTP {response.status_code}{suffix}")

    def set_location(self, hashes: str, location: str) -> None:
        response = self._request(
            "POST", "/api/v2/torrents/setLocation", data={"hashes": hashes, "location": location}
        )
        if response.status_code != 200:
            detail = response.text.strip()
            suffix = f": {detail}" if detail else ""
            raise QbitError(f"torrents/setLocation: HTTP {response.status_code}{suffix}")

    def create_category(self, category: str, save_path: Optional[str] = None) -> None:
        data = {"category": category}
        if save_path:
            data["savePath"] = save_path
        response = self._request("POST", "/api/v2/torrents/createCategory", data=data)
        # 409 : la catégorie a été créée entre-temps, rien à faire.
        if response.status_code not in (200, 409):
            detail = response.text.strip()
            suffix = f": {detail}" if detail else ""
            raise QbitError(f"torrents/createCategory: HTTP {response.status_code}{suffix}")

    def add_torrent(
        self,
        urls: str,
        savepath: Optional[str] = None,
        category: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
        poll_interval: Optional[float] = None,
    ) -> dict[str, Any]:
        """Ajoute un torrent et vérifie qu'il apparaît réellement.

        qBittorrent 4.x répond le texte ``Ok.``, 5.x (WebAPI >= 2.11) un corps
        JSON ``{"added_torrent_ids": [...], "success_count": ..., ...}``. Dans
        les deux cas le code HTTP reste 200 même quand rien n'est ajouté : on
        relève les hashes avant l'appel, on interprète la réponse, puis on
        attend (durée bornée) que le hash annoncé — ou, faute d'identifiant,
        un nouveau torrent — soit visible dans ``/torrents/info``.

        Retourne l'entrée ``/torrents/info`` du torrent ajouté. Lève
        :class:`QbitError` si l'ajout est refusé ou non confirmé, en citant le
        corps brut tronqué.
        """
        wait = self._add_timeout if timeout is None else timeout
        interval = self._poll_interval if poll_interval is None else poll_interval
        before = {_hash_of(torrent) for torrent in self.torrents_info()}

        data: dict[str, str] = {"urls": urls}
        if savepath:
            data["savepath"] = savepath
        if category:
            data["category"] = category
        response = self._request("POST", "/api/v2/torrents/add", data=data)
        raw = _truncate(response.text.strip())
        if response.status_code != 200:
            suffix = f": {raw}" if raw else ""
            raise QbitError(f"torrents/add: HTTP {response.status_code}{suffix}")

        expected = _parse_add_response(response) or _hashes_from_urls(urls)
        if expected:
            return self._wait_for_hashes(expected, wait, interval, raw)
        return self._wait_for_new_torrents_after_add(before, wait, interval, raw)

    def _wait_for_hashes(
        self, hashes: list[str], wait: float, interval: float, raw: str
    ) -> dict[str, Any]:
        """Attend que les hashes annoncés soient visibles dans /torrents/info."""
        deadline = time.monotonic() + wait
        while True:
            by_hash = {_hash_of(t): t for t in self.torrents_info()}
            if all(h in by_hash for h in hashes):
                return by_hash[hashes[0]]
            if time.monotonic() >= deadline:
                missing = [h for h in hashes if h not in by_hash]
                raise QbitError(
                    "torrents/add: hash(s) absent(s) de /torrents/info après "
                    f"{wait:g} s: {missing} (réponse qBittorrent: {raw})"
                )
            time.sleep(interval)

    def _wait_for_new_torrents_after_add(
        self, before: set[str], wait: float, interval: float, raw: str
    ) -> dict[str, Any]:
        """Repli 4.x : attend l'apparition d'un hash absent de l'état initial."""
        deadline = time.monotonic() + wait
        while True:
            added = [
                t for t in self.torrents_info() if _hash_of(t) and _hash_of(t) not in before
            ]
            if added:
                return added[0]
            if time.monotonic() >= deadline:
                raise QbitError(
                    "torrents/add: aucun nouveau torrent dans /torrents/info "
                    f"après {wait:g} s (réponse qBittorrent: {raw})"
                )
            time.sleep(interval)

    def torrents_info(self) -> list[dict[str, Any]]:
        response = self._request("GET", "/api/v2/torrents/info")
        if response.status_code != 200:
            raise QbitError(f"torrents/info: HTTP {response.status_code}")
        return list(response.json() or [])


_MAGNET_BTIH = re.compile(r"xt=urn:btih:([0-9a-zA-Z]{32,40})", re.IGNORECASE)
_RAW_BODY_LIMIT = 300


def _truncate(text: str, limit: int = _RAW_BODY_LIMIT) -> str:
    """Corps brut borné : assez pour diagnostiquer, jamais un mur de texte."""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _as_count(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _parse_add_response(response: httpx.Response) -> list[str]:
    """Interprète la réponse de ``torrents/add``.

    Retourne la liste des hashes annoncés par qBittorrent 5.x (vide pour le
    format 4.x ``Ok.``). Lève :class:`QbitError` si l'ajout est refusé, en
    incluant le corps brut tronqué.
    """
    body = (response.text or "").strip()
    # 4.x : texte « Ok. » (5.x peut aussi répondre vide sur certains builds).
    if body in ("", "Ok."):
        return []
    try:
        payload = json.loads(body)
    except ValueError:
        raise QbitError(
            f"torrents/add refusé: corps inattendu {_truncate(body)!r}"
        ) from None
    if not isinstance(payload, dict):
        raise QbitError(f"torrents/add refusé: corps JSON inattendu {_truncate(body)!r}")

    added = [
        str(item).lower()
        for item in (payload.get("added_torrent_ids") or [])
        if item
    ]
    success = _as_count(payload.get("success_count"))
    failure = _as_count(payload.get("failure_count"))
    pending = _as_count(payload.get("pending_count"))
    if success >= 1 or added:
        return added
    raise QbitError(
        "torrents/add refusé: success_count="
        f"{success}, failure_count={failure}, pending_count={pending}, "
        f"corps={_truncate(body)!r}"
    )


def _hashes_from_urls(urls: str) -> list[str]:
    """Hashes connus d'avance : un aimant porte son infohash en clair."""
    if not urls.lower().startswith("magnet:"):
        return []
    # Import local : le client reste utilisable sans charger les modèles.
    from app.models import canonical_info_hash

    hashes = (canonical_info_hash(match) for match in _MAGNET_BTIH.findall(urls))
    return [info_hash for info_hash in hashes if info_hash]


def _hash_of(torrent: dict[str, Any]) -> str:
    return str(torrent.get("hash") or "").lower()


def _norm_path(path: Any) -> str:
    """qBittorrent peut rendre un dossier avec ou sans barre finale."""
    return str(path or "").rstrip("/")


def _matches(torrent: dict[str, Any], savepath: Optional[str], category: Optional[str]) -> bool:
    """Vrai si l'entrée ``/torrents/info`` reflète les options demandées."""
    if category and str(torrent.get("category") or "") != category:
        return False
    if savepath and _norm_path(torrent.get("save_path")) != _norm_path(savepath):
        return False
    return True
