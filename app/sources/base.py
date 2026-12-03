"""Interface commune des sources et état de santé par source."""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Optional

from app.models import Result


class SourceState:
    """État observable d'une source, exposé par /health et /sources."""

    def __init__(self, name: str, kind: str = "torrent") -> None:
        self.name = name
        self.kind = kind
        self.configured = False
        self.status = "disabled"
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
