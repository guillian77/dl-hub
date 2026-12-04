"""Sonde de vivacité des sources, bornée dans le temps.

Chaque source sait répondre à un test léger (voir ``BaseSource.probe``). Ce
module les exécute en parallèle, borne chaque attente, et alimente l'état
exposé par ``GET /sources`` et ``GET /health``.

Trois verdicts utiles, jamais confondus :

- ``ok`` : la source sert ;
- ``degraded`` : elle répond mais ne rend rien d'exploitable (recherche vide,
  403 Cloudflare, Prowlarr avec des indexeurs en échec) ;
- ``error`` : injoignable (DNS, TLS, délai, connexion refusée, exception).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Iterable, Optional

from app.models import utc_now
from app.sources.base import (
    STATUS_DEGRADED,
    STATUS_DISABLED,
    STATUS_ERROR,
    STATUS_OK,
    BaseSource,
    ProbeResult,
)

DEFAULT_QUERY = "matrix"
DEFAULT_TIMEOUT = 10.0
# Un site vivant peut légitimement ne rien rendre pour une requête quelconque ;
# c'est pourquoi la vivacité utilise une requête de référence (LIVENESS_QUERY)
# qui existe forcément. En dessous de ce seuil, la source est dégradée : le
# parseur ne trouve plus rien, même sur un terme connu.
DEFAULT_MIN_RESULTS = 1


class LivenessChecker:
    def __init__(
        self,
        sources: Iterable[BaseSource],
        *,
        query: str = DEFAULT_QUERY,
        timeout: float = DEFAULT_TIMEOUT,
        min_results: int = DEFAULT_MIN_RESULTS,
        max_workers: Optional[int] = None,
    ) -> None:
        self.sources = list(sources)
        self.query = query
        self.timeout = timeout
        self.min_results = max(1, int(min_results))
        self.max_workers = max_workers or max(4, min(16, len(self.sources) or 1))

    def run(self) -> dict[str, Any]:
        started = time.monotonic()
        counts = {STATUS_OK: 0, STATUS_DEGRADED: 0, STATUS_ERROR: 0, STATUS_DISABLED: 0}
        targets: list[BaseSource] = []
        for source in self.sources:
            if not source.state.configured:
                # Non configurée : aucune requête réseau, l'état reste explicite.
                source.state.status = STATUS_DISABLED
                counts[STATUS_DISABLED] += 1
            else:
                targets.append(source)

        # Marge au-dessus des délais HTTP : une sonde ne doit jamais bloquer la
        # passe entière, même si un site accepte la connexion puis se tait.
        budget = self.timeout * 2 + 5
        if targets:
            pool = ThreadPoolExecutor(max_workers=min(len(targets), self.max_workers))
            try:
                futures = {pool.submit(self._probe_one, source): source for source in targets}
                for future, source in futures.items():
                    try:
                        probe = future.result(timeout=budget)
                    except FuturesTimeout:
                        probe = ProbeResult(
                            STATUS_ERROR, int(budget * 1000), "délai dépassé (sonde bloquée)"
                        )
                    except Exception as exc:  # noqa: BLE001 - isolation par source
                        probe = ProbeResult(
                            STATUS_ERROR, 0, f"{type(exc).__name__}: {exc}"
                        )
                    probe = self._apply_reference_threshold(probe)
                    self._record(source, probe)
                    counts[probe.status] = counts.get(probe.status, 0) + 1
            finally:
                # Ne jamais attendre un thread bloqué : les délais HTTP le bornent.
                pool.shutdown(wait=False)

        return {
            "run_at": utc_now(),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "query": self.query,
            "counts": counts,
            "sources": {source.name: source.state.as_dict() for source in self.sources},
        }

    # -- interne ------------------------------------------------------------
    def _apply_reference_threshold(self, probe: ProbeResult) -> ProbeResult:
        """Dégrade une sonde « ok » qui ne prouve pas la recherche de référence.

        Un parseur cassé répond 200 et ne rend rien : sans ce garde-fou, la
        source resterait ``ok`` avec 0 résultat et la panne serait invisible.
        Les sondes qui ne comptent pas de résultats (``result_count is None``)
        ne sont pas jugées ici.
        """
        count = probe.result_count
        if probe.status != STATUS_OK or count is None or count >= self.min_results:
            return probe
        return ProbeResult(
            STATUS_DEGRADED,
            probe.latency_ms,
            f"{count} résultat(s) pour la requête de référence {self.query!r} "
            f"(seuil {self.min_results}) : recherche muette, parseur ou site en cause",
            result_count=count,
        )

    def _probe_one(self, source: BaseSource) -> ProbeResult:
        try:
            probe = source.probe(query=self.query, timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001 - une sonde ne fait jamais échouer la passe
            return ProbeResult(STATUS_ERROR, 0, f"{type(exc).__name__}: {exc}")
        if not isinstance(probe, ProbeResult):
            return ProbeResult(STATUS_ERROR, 0, "sonde sans verdict")
        return probe

    @staticmethod
    def _record(source: BaseSource, probe: ProbeResult) -> None:
        state = source.state
        state.status = probe.status
        # Le message sert de diagnostic court pour degraded comme pour error.
        state.last_error = None if probe.status == STATUS_OK else probe.message
        state.last_checked = utc_now()
        state.last_latency_ms = probe.latency_ms
        # Le compte de la recherche de référence remplace le compteur de la
        # dernière recherche utilisateur : c'est lui qui a jugé la source.
        if probe.result_count is not None:
            state.last_result_count = probe.result_count
