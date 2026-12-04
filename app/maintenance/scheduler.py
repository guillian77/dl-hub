"""Planificateur interne des passes de maintenance.

Un seul processus, aucune dépendance à un cron externe : chaque travail tourne
dans sa propre tâche asyncio et son exécution bloquante est déportée dans un
thread (``asyncio.to_thread``). Trois garanties, testées :

- deux passes d'un même travail ne se chevauchent jamais (verrou non bloquant,
  la seconde est ``skipped``) ;
- une exception dans une passe est enregistrée et **ne tue pas la boucle** ;
- ``stop()`` annule proprement les tâches au shutdown de l'application.

``last_run``/``next_run`` sont exposés en ISO 8601 UTC et repris par
``/health``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso_in(seconds: float) -> str:
    return (
        datetime.now(timezone.utc) + timedelta(seconds=max(0.0, seconds))
    ).isoformat(timespec="seconds")


@dataclass
class JobState:
    """État et verrou d'un travail périodique.

    ``func`` à ``None`` signifie « travail désactivé » (par exemple le
    rafraîchissement des plugins quand qBittorrent n'est pas configuré) : la
    passe répond alors ``disabled`` sans rien tenter.
    """

    name: str
    interval_s: float
    func: Optional[Callable[[], Any]]
    enabled: bool = True
    last_run: Optional[str] = None
    last_status: Optional[str] = None
    last_error: Optional[str] = None
    last_duration_ms: Optional[int] = None
    last_result: Any = None
    runs: int = 0
    failures: int = 0
    skipped: int = 0
    running: bool = False
    next_at: Optional[float] = None  # échéance monotone
    clock: Callable[[], float] = time.monotonic
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def next_run(self) -> Optional[str]:
        if self.next_at is None:
            return None
        return _iso_in(self.next_at - self.clock())

    def execute(self) -> tuple[bool, Any]:
        """Exécute la passe une fois, en refusant tout chevauchement."""
        if not self.enabled or self.func is None:
            return False, {"status": "disabled", "job": self.name}
        if not self._lock.acquire(blocking=False):
            # Une passe est déjà en cours : on laisse passer ce tour plutôt que
            # d'empiler un second appel réseau sur le même upstream.
            self.skipped += 1
            self.next_at = self.clock() + self.interval_s
            return False, {"status": "busy", "job": self.name}
        self.running = True
        started = self.clock()
        try:
            result = self.func()
        except Exception as exc:  # noqa: BLE001 - une passe ne tue jamais la boucle
            self.last_status = "error"
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_result = None
            self.failures += 1
            return False, {"status": "error", "job": self.name, "error": self.last_error}
        else:
            self.last_status = "ok"
            self.last_error = None
            self.last_result = result
            return True, result
        finally:
            self.running = False
            self._lock.release()
            self.last_duration_ms = int((self.clock() - started) * 1000)
            self.last_run = _iso_now()
            self.runs += 1
            self.next_at = self.clock() + self.interval_s

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "enabled": bool(self.enabled and self.func is not None),
            "interval_s": self.interval_s,
            "running": self.running,
            "last_run": self.last_run,
            "next_run": self.next_run,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "last_duration_ms": self.last_duration_ms,
            "runs": self.runs,
            "failures": self.failures,
            "skipped": self.skipped,
            "last_result": self.last_result,
        }


class MaintenanceScheduler:
    """Boucle asyncio par travail, démarrée et arrêtée avec l'application."""

    def __init__(
        self,
        jobs: dict[str, JobState],
        *,
        clock: Callable[[], float] = time.monotonic,
        shutdown_timeout: float = 10.0,
    ) -> None:
        self.jobs = dict(jobs)
        self._clock = clock
        self._shutdown_timeout = shutdown_timeout
        self._stop: Optional[asyncio.Event] = None
        self._tasks: list[asyncio.Task] = []
        self.started_at: Optional[str] = None

    # -- cycle de vie -------------------------------------------------------
    async def start(self) -> None:
        """Démarre une tâche par travail actif ; la première passe attend son intervalle."""
        if self._tasks:
            return
        self._stop = asyncio.Event()
        self.started_at = _iso_now()
        for job in self.jobs.values():
            if not job.enabled or job.func is None:
                continue
            job.next_at = self._clock() + job.interval_s
            self._tasks.append(
                asyncio.create_task(self._loop(job), name=f"maintenance-{job.name}")
            )

    async def stop(self) -> None:
        """Arrêt propre : réveille les boucles, borne l'attente, annule le reste."""
        if self._stop is None:
            return
        self._stop.set()
        tasks, self._tasks = self._tasks, []
        self._stop = None
        if not tasks:
            return
        done, pending = await asyncio.wait(tasks, timeout=self._shutdown_timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    # -- boucle -------------------------------------------------------------
    async def _loop(self, job: JobState) -> None:
        stop = self._stop
        if stop is None:  # arrêt demandé avant le démarrage de la tâche
            return
        while not stop.is_set():
            delay = (
                max(0.0, job.next_at - self._clock())
                if job.next_at is not None
                else job.interval_s
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
                return  # stop() demandé
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise
            try:
                await asyncio.to_thread(job.execute)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - dernier filet : la boucle survit
                continue

    # -- pilotage manuel ----------------------------------------------------
    def run_now(self, name: str) -> dict[str, Any]:
        """Lance une passe immédiatement (endpoint ``POST /maintenance/run``)."""
        job = self.jobs.get(name)
        if job is None:
            return {"status": "unknown", "job": name}
        ok, result = job.execute()
        if ok:
            return {"status": "ok", "job": name, "result": result}
        if isinstance(result, dict):
            return result
        return {"status": "error", "job": name}

    def status(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "started_at": self.started_at,
            "jobs": {name: job.as_dict() for name, job in self.jobs.items()},
        }
