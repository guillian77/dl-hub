"""Configuration de dl-hub, entièrement lue dans l'environnement.

Aucun identifiant n'est écrit dans le code : tout vient des variables
d'environnement du conteneur (voir README.md).
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env(*names: str, default: str = "") -> str:
    """Retourne la première variable d'environnement renseignée."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return default


def _env_list(name: str) -> tuple[str, ...]:
    """Liste séparée par des virgules, espaces et entrées vides retirés.

    L'ordre est conservé et les doublons sont supprimés : la liste sert d'ordre
    d'installation des plugins.
    """
    raw = os.environ.get(name) or ""
    seen: dict[str, None] = {}
    for chunk in raw.split(","):
        item = chunk.strip()
        if item:
            seen.setdefault(item, None)
    return tuple(seen)


# Dépôts de plugins qBittorrent encore vivants, vérifiés en réel (HTTP 200 et
# installation acceptée par qBittorrent 5.3.1 / WebAPI 2.16.2). Ce sont des
# fichiers ``.py`` précis, pas des dépôts entiers : installer trente plugins
# d'un coup casserait la recherche plus qu'autre chose.
DEFAULT_PLUGIN_SOURCES: tuple[str, ...] = (
    "https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/torrentscsv.py",
    "https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/limetorrents.py",
    "https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/eztv.py",
    "https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/solidtorrents.py",
    "https://raw.githubusercontent.com/qbittorrent/search-plugins/master/nova3/engines/torlock.py",
    "https://raw.githubusercontent.com/LightDestory/qBittorrent-Search-Plugins/master/src/engines/nyaa.py",
    "https://raw.githubusercontent.com/LightDestory/qBittorrent-Search-Plugins/master/src/engines/torrentgalaxy.py",
)


@dataclass(frozen=True)
class Settings:
    qbit_url: str
    qbit_user: str
    qbit_pass: str
    prowlarr_url: str
    prowlarr_api_key: str
    db_path: str
    port: int
    savepath: str
    category: str
    http_timeout: float = 10.0
    search_timeout: float = 20.0
    grab_timeout: float = 15.0
    host: str = "0.0.0.0"
    jd_watch_dir: str = ""
    # Refus de démarrer si JD_WATCH_DIR n'est pas un vrai point de montage.
    # Faux par défaut : l'entrypoint avertit et /readyz passe en 503, sans
    # empêcher un démarrage volontairement hors conteneur.
    jd_watch_strict: bool = False
    jd_consume_timeout: float = 60.0
    ddl_enabled: bool = False
    # Sources torrent scrapées (sites français). Activées par défaut : elles
    # ne coûtent rien tant qu'aucune recherche ne les interroge et exposent
    # un aimant directement consommable par qBittorrent.
    cpasbien_enabled: bool = True
    oxtorrent_enabled: bool = True
    # --- lot 3 : maintenance ------------------------------------------------
    plugin_sources: tuple[str, ...] = DEFAULT_PLUGIN_SOURCES
    plugin_refresh_interval_hours: float = 12.0
    liveness_interval_hours: float = 24.0
    maintenance_enabled: bool = True
    probe_query: str = "matrix"
    probe_timeout: float = 10.0
    # Nombre minimal de résultats attendus sur la requête de référence. En
    # dessous, la source est dégradée : la recherche ne rend plus rien alors
    # qu'elle le devrait (parseur cassé, site changé).
    probe_min_results: int = 1
    # Jeton partagé exigé sur POST /maintenance/run. Vide = endpoint désactivé
    # (404) : il n'existe aucune version ouverte par défaut.
    maintenance_token: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            qbit_url=_env("QBIT_URL").rstrip("/"),
            qbit_user=_env("QBIT_USER"),
            qbit_pass=_env("QBIT_PASS"),
            prowlarr_url=_env("PROWLARR_URL").rstrip("/"),
            # PROWLARR_API_KEY est le nom du contrat d'issue ; PROWLARR_KEY
            # reste accepté pour les déploiements déjà configurés.
            prowlarr_api_key=_env("PROWLARR_API_KEY", "PROWLARR_KEY"),
            # DLHUB_DB_PATH est le nom du contrat d'issue ; DLHUB_DB est
            # l'alias historique.
            db_path=_env("DLHUB_DB_PATH", "DLHUB_DB", default="dlhub.db"),
            port=int(_env("PORT", default="8089")),
            savepath=_env("QBIT_SAVEPATH", default=""),
            category=_env("QBIT_CATEGORY", default="dl-hub"),
            # Attente bornée de l'apparition du torrent après un grab plugin.
            grab_timeout=float(_env("QBIT_GRAB_TIMEOUT", default="15")),
            host=_env("HOST", default="0.0.0.0"),
            # Dossier surveillé par JDownloader (FolderWatch). Vide = DDL
            # désactivé côté envoi, les parseurs restent interrogeables.
            jd_watch_dir=_env("JD_WATCH_DIR"),
            jd_watch_strict=_env("JD_WATCH_STRICT", default="0").lower()
            in {"1", "true", "yes", "on"},
            jd_consume_timeout=float(_env("JD_CONSUME_TIMEOUT", default="60")),
            # Permet de couper les trois parseurs DDL (tests, déploiement).
            ddl_enabled=_env("DDL_ENABLED", default="1").lower() not in {"0", "false", "no", "off"},
            cpasbien_enabled=_env("CPASBIEN_ENABLED", default="1").lower()
            not in {"0", "false", "no", "off"},
            oxtorrent_enabled=_env("OXTORRENT_ENABLED", default="1").lower()
            not in {"0", "false", "no", "off"},
            # --- lot 3 : maintenance ----------------------------------------
            plugin_sources=_env_list("PLUGIN_SOURCES") or DEFAULT_PLUGIN_SOURCES,
            plugin_refresh_interval_hours=float(
                _env("PLUGIN_REFRESH_INTERVAL_HOURS", default="12")
            ),
            liveness_interval_hours=float(_env("LIVENESS_INTERVAL_HOURS", default="24")),
            maintenance_enabled=_env("MAINTENANCE_ENABLED", default="1").lower()
            not in {"0", "false", "no", "off"},
            # Requête utilisée par les sondes : une recherche réelle mais banale.
            probe_query=_env("LIVENESS_QUERY", default="matrix"),
            probe_timeout=float(_env("PROBE_TIMEOUT", default="10")),
            probe_min_results=max(1, int(_env("LIVENESS_MIN_RESULTS", default="1"))),
            # Jeton du déclenchement manuel des passes de maintenance.
            maintenance_token=_env("MAINTENANCE_TOKEN"),
        )


    @property
    def qbit_configured(self) -> bool:
        return bool(self.qbit_url and self.qbit_user and self.qbit_pass)

    @property
    def prowlarr_configured(self) -> bool:
        return bool(self.prowlarr_url and self.prowlarr_api_key)
