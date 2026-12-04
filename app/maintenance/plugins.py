"""Mise à jour automatique des plugins de recherche qBittorrent.

qBittorrent ne met à jour que **ses** plugins ; un plugin tiers reste figé
jusqu'à ce qu'on le réinstalle. Le seul mécanisme est
``POST /api/v2/search/installPlugin`` avec un paramètre de formulaire
``sources`` (une URL de fichier ``.py``, plusieurs séparées par des virgules).

Piège vérifié sur qBittorrent 5.3.1 / WebAPI 2.16.2 : cet endpoint répond
**HTTP 200 même quand rien n'est installé** (URL morte, fichier invalide). Le
code HTTP ne prouve donc rien. Ce module :

1. télécharge le fichier de chaque source pour lire son en-tête
   ``# VERSION:`` et éviter une réinstallation inutile ;
2. appelle ``installPlugin`` quand la version distante diffère (ou que le
   plugin est absent) ;
3. relit ``/search/plugins`` jusqu'à voir la version attendue, et ne déclare
   une réussite que sur cette preuve.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse

import httpx

from app.clients.qbittorrent import QbitClient
from app.models import utc_now
from app.sources.ddl.base import USER_AGENT

_VERSION_RE = re.compile(r"^#\s*VERSION:\s*(\S+)", re.MULTILINE)
_FETCH_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/x-python,text/plain,*/*",
}

ACTION_INSTALLED = "installed"
ACTION_UPDATED = "updated"
ACTION_UNCHANGED = "unchanged"
ACTION_FAILED = "failed"


def plugin_name_from_url(url: str) -> str:
    """Nom attendu du plugin : qBittorrent le dérive du nom de fichier."""
    path = urlparse(url.strip()).path
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".py"):
        name = name[: -len(".py")]
    return name.strip()


def remote_version(text: str) -> Optional[str]:
    """Lit l'en-tête ``# VERSION:`` d'un fichier de plugin, sinon ``None``."""
    match = _VERSION_RE.search(text[:2000])
    return match.group(1).strip() if match else None


def _version_key(value: Any) -> Optional[tuple[int, ...]]:
    parts = re.findall(r"\d+", str(value))
    if not parts:
        return None
    numbers = [int(part) for part in parts]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()  # qBittorrent rend « 1 » pour un en-tête « 1.0 »
    return tuple(numbers)


def versions_equal(left: Any, right: Any) -> bool:
    """Compare deux versions de plugin de façon tolérante (``1.0`` == ``1``).

    qBittorrent n'expose pas l'en-tête brut : il normalise la version
    (``# VERSION: 1.0`` devient ``1``). Sans cette normalisation, chaque passe
    réinstallerait le plugin en croyant à une mise à jour.
    """
    if left is None or right is None:
        return False
    if str(left).strip() == str(right).strip():
        return True
    key_left, key_right = _version_key(left), _version_key(right)
    return key_left is not None and key_left == key_right


class PluginRefresher:
    def __init__(
        self,
        client: QbitClient,
        sources: Sequence[str],
        *,
        fetch: Optional[Callable[[str], str]] = None,
        timeout: float = 10.0,
        verify_timeout: float = 5.0,
        poll_interval: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.sources = [source.strip() for source in sources if source and source.strip()]
        self._fetch = fetch or self._http_fetch
        self.timeout = timeout
        self.verify_timeout = verify_timeout
        self.poll_interval = poll_interval
        self._sleep = sleep
        # qBittorrent peut enregistrer un plugin sous un autre nom que celui de
        # son fichier. Le nom réellement installé est appris à la relecture et
        # conservé par URL : sans cela, la passe suivante ne retrouve plus le
        # plugin et le réinstalle indéfiniment (issue #22).
        self._resolved_names: dict[str, str] = {}

    # -- passe complète ------------------------------------------------------
    def refresh(self) -> dict[str, Any]:
        started = time.monotonic()
        plugins = self._list()
        outcomes: list[dict[str, Any]] = []
        for url in self.sources:
            outcome, plugins = self._refresh_one(url, plugins)
            outcomes.append(outcome)
        return {
            "run_at": utc_now(),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "sources": outcomes,
            "installed": [o["plugin"] for o in outcomes if o["action"] == ACTION_INSTALLED],
            "updated": [o["plugin"] for o in outcomes if o["action"] == ACTION_UPDATED],
            "unchanged": [o["plugin"] for o in outcomes if o["action"] == ACTION_UNCHANGED],
            "failed": [o["plugin"] for o in outcomes if o["action"] == ACTION_FAILED],
            "plugins_total": len(plugins),
            "plugins_enabled": sum(1 for p in plugins.values() if p.get("enabled")),
        }

    # -- une source ----------------------------------------------------------
    def _refresh_one(
        self, url: str, installed: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        name = plugin_name_from_url(url)
        current_key, current = self._locate(url, name, installed)
        outcome: dict[str, Any] = {
            "source": url,
            "plugin": current_key or name,
            "action": ACTION_FAILED,
            "remote_version": None,
            "installed_version": current.get("version") if current else None,
            "error": None,
        }

        try:
            text = self._fetch(url)
        except Exception as exc:  # noqa: BLE001 - une source cassée n'arrête pas les autres
            outcome["error"] = f"téléchargement: {type(exc).__name__}: {exc}"
            return outcome, installed

        remote = remote_version(text)
        outcome["remote_version"] = remote

        if current is not None and versions_equal(current.get("version"), remote):
            outcome["action"] = ACTION_UNCHANGED
            return outcome, installed

        # Instantané avant installation : sert à reconnaître une entrée dont la
        # version a changé, quand le nom installé diffère du nom de fichier.
        previous = {key: str(plugin.get("version")) for key, plugin in installed.items()}
        try:
            self.client.install_plugin_sources([url], timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001 - erreur HTTP isolée par source
            outcome["error"] = f"installPlugin: {type(exc).__name__}: {exc}"
            return outcome, installed

        found, plugins, error = self._verify(
            name, remote, set(installed), previous, alias=self._resolved_names.get(url)
        )
        if found is None:
            outcome["error"] = error
            return outcome, installed

        real_name = str(found.get("name") or name)
        self._resolved_names[url] = real_name
        # Réindexe immédiatement la liste de la passe sous le nom réel : une
        # autre source de la même passe voit le plugin comme déjà présent.
        plugins.setdefault(real_name, found)
        existed = current is not None or real_name in previous
        outcome["action"] = ACTION_UPDATED if existed else ACTION_INSTALLED
        outcome["plugin"] = real_name
        outcome["installed_version"] = found.get("version")
        return outcome, plugins

    def _locate(
        self, url: str, name: str, installed: dict[str, dict[str, Any]]
    ) -> tuple[Optional[str], Optional[dict[str, Any]]]:
        """Retrouve un plugin par son nom de fichier ou son nom réel appris."""
        for key in (self._resolved_names.get(url), name):
            if key and key in installed:
                return key, installed[key]
        return None, None

    def _verify(
        self,
        name: str,
        remote: Optional[str],
        known_names: set[str],
        previous: Optional[dict[str, str]] = None,
        alias: Optional[str] = None,
    ) -> tuple[Optional[dict[str, Any]], dict[str, dict[str, Any]], str]:
        """Relit la liste des plugins jusqu'à voir la version attendue.

        Retourne ``(plugin vu ou None, liste courante, message d'erreur)``.
        Le cas « plugin installé sous un autre nom que son fichier » est
        couvert de trois façons : nom appris d'une passe précédente (``alias``),
        unique nouveau nom apparu, ou unique version modifiée pour atteindre la
        version distante.
        """
        previous = previous or {}
        deadline = time.monotonic() + self.verify_timeout
        while True:
            plugins = self._list()
            for candidate in (name, alias):
                if candidate and candidate in plugins:
                    if self._version_matches(plugins[candidate], remote):
                        return plugins[candidate], plugins, ""
            appeared = [key for key in plugins if key not in known_names]
            appeared = [
                key for key in appeared if self._version_matches(plugins[key], remote)
            ]
            changed = [
                key
                for key, plugin in plugins.items()
                if key in previous
                and previous[key] != str(plugin.get("version"))
                and self._version_matches(plugin, remote)
            ]
            if len(appeared) == 1:
                return plugins[appeared[0]], plugins, ""
            if len(changed) == 1:
                return plugins[changed[0]], plugins, ""
            if time.monotonic() >= deadline:
                expected = f" (version {remote} attendue)" if remote else ""
                return (
                    None,
                    plugins,
                    "installPlugin a répondu HTTP 200 mais le plugin "
                    f"{name!r}{expected} n'apparaît pas dans /search/plugins",
                )
            self._sleep(self.poll_interval)

    def _list(self) -> dict[str, dict[str, Any]]:
        return {
            str(plugin.get("name")): plugin
            for plugin in self.client.search_plugins(timeout=self.timeout)
        }

    @staticmethod
    def _version_matches(plugin: dict[str, Any], remote: Optional[str]) -> bool:
        if remote is None:
            # Pas d'en-tête VERSION : présence du plugin = seule preuve possible.
            return True
        return versions_equal(plugin.get("version"), remote)

    def _http_fetch(self, url: str) -> str:
        response = httpx.get(
            url, headers=_FETCH_HEADERS, timeout=self.timeout, follow_redirects=True
        )
        response.raise_for_status()
        return response.text
