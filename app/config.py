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
        )

    @property
    def qbit_configured(self) -> bool:
        return bool(self.qbit_url and self.qbit_user and self.qbit_pass)

    @property
    def prowlarr_configured(self) -> bool:
        return bool(self.prowlarr_url and self.prowlarr_api_key)
