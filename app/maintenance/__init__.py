"""Maintenance automatique de dl-hub (lot 3).

Trois briques, volontairement séparées et testables sans réseau :

- :mod:`app.maintenance.plugins` : rafraîchissement des plugins qBittorrent
  depuis une liste d'URL de fichiers ``.py`` ;
- :mod:`app.maintenance.liveness` : sonde de vivacité de chaque source, bornée
  dans le temps, qui alimente l'état exposé par ``/sources`` ;
- :mod:`app.maintenance.scheduler` : planificateur asynchrone interne, sans
  cron externe ni alerte sortante.

Aucune de ces briques n'envoie de notification : dl-hub expose un état, un
cron Hermes s'occupe de le lire et d'alerter.
"""

from app.maintenance.liveness import LivenessChecker
from app.maintenance.plugins import PluginRefresher, plugin_name_from_url
from app.maintenance.scheduler import JobState, MaintenanceScheduler

__all__ = [
    "JobState",
    "LivenessChecker",
    "MaintenanceScheduler",
    "PluginRefresher",
    "plugin_name_from_url",
]
