"""Interface commune des sources et état de santé par source."""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

from app.models import Result

# États d'une source, exposés tels quels par /health et /sources.
STATUS_OK = "ok"
STATUS_DEGRADED = "degraded"  # répond mais inutilisable (recherche cassée, 403…)
STATUS_ERROR = "error"  # injoignable, erreur de transport, exception
STATUS_DISABLED = "disabled"  # non configurée : aucune sonde envoyée
STATUS_UNKNOWN = "unknown"  # configurée, jamais sondée


@dataclass(frozen=True)
class ProbeResult:
    """Verdict d'une sonde de vivacité, borné dans le temps par l'appelant.

    ``degraded`` existe pour ne pas confondre un site qui répond 200 avec une
    recherche vide (ou un 403 Cloudflare) d'un site réellement injoignable.
    """

    status: str
    latency_ms: int
    message: Optional[str] = None
    # Nombre de résultats produits par la recherche de référence, quand la
    # sonde en fait une. ``None`` : sonde qui ne compte pas (liste de plugins,
    # /health d'un indexeur) et que le seuil de vivacité ne juge donc pas.
    result_count: Optional[int] = None


def classify_probe_error(exc: BaseException) -> tuple[str, str]:
    """Traduit une exception de sonde en (statut, message court).

    Un délai dépassé ou une erreur de transport signifie « injoignable »
    (``error``). Un code HTTP d'erreur signifie que le service répond mais
    refuse de servir : c'est dégradé, pas injoignable.
    """
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return STATUS_ERROR, f"délai dépassé ({type(exc).__name__})"
    if isinstance(exc, httpx.TransportError):
        return STATUS_ERROR, f"injoignable ({type(exc).__name__})"
    if isinstance(exc, httpx.HTTPStatusError):
        return STATUS_DEGRADED, f"HTTP {exc.response.status_code}"
    return STATUS_ERROR, f"{type(exc).__name__}: {exc}"


class SourceState:
    """État observable d'une source, exposé par /health et /sources."""

    def __init__(self, name: str, kind: str = "torrent") -> None:
        self.name = name
        self.kind = kind
        self.configured = False
        self.status = STATUS_DISABLED
        self.last_error: Optional[str] = None
        self.last_checked: Optional[str] = None
        self.last_latency_ms: Optional[int] = None
        self.last_result_count = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "configured": self.configured,
            "status": self.status,
            "last_error": self.last_error,
            "last_checked": self.last_checked,
            "last_latency_ms": self.last_latency_ms,
            "last_result_count": self.last_result_count,
        }



class SourceRegistry:
    """Registre thread-safe : les recherches tournent en parallèle."""

    def __init__(self, names: list[tuple[str, str]]) -> None:
        self._lock = threading.Lock()
        self._states = {name: SourceState(name, kind) for name, kind in names}

    def get(self, name: str) -> SourceState:
        return self._states[name]

    def all(self) -> list[SourceState]:
        return list(self._states.values())


class BaseSource(ABC):
    name: str = "base"
    kind: str = "torrent"

    def __init__(self, registry: SourceRegistry) -> None:
        self.registry = registry

    @property
    def state(self) -> SourceState:
        return self.registry.get(self.name)

    @abstractmethod
    def _search(self, query: str, filters: dict[str, Any]) -> list[Result]:
        ...

    def probe(self, query: str = "matrix", timeout: Optional[float] = None) -> ProbeResult:
        """Sonde de vivacité légère, bornée par ``timeout``.

        Volontairement distincte de :meth:`search` : une sonde ne doit ni
        lancer une recherche complète (coûteuse côté qBittorrent) ni enrichir
        des fiches. Chaque source concrète l'implémente avec l'appel le moins
        cher qui prouve qu'elle sait encore servir.
        """
        raise NotImplementedError(f"{type(self).__name__}.probe")

    def search(self, query: str, filters: Optional[dict[str, Any]] = None) -> list[Result]:
        """Recherche isolée : une source en échec ne casse jamais l'appel global."""
        filters = filters or {}
        state = self.state
        if not state.configured:
            return []
        started = time.monotonic()
        try:
            results = self._search(query, filters)
        except Exception as exc:  # noqa: BLE001 - isolation volontaire par source
            state.status = "error"
            state.last_error = f"{type(exc).__name__}: {exc}"
            state.last_checked = _now()
            state.last_latency_ms = int((time.monotonic() - started) * 1000)
            state.last_result_count = 0
            return []
        state.status = "ok"
        state.last_error = None
        state.last_checked = _now()
        state.last_latency_ms = int((time.monotonic() - started) * 1000)
        state.last_result_count = len(results)
        return results


def _now() -> str:
    from app.models import utc_now

    return utc_now()
