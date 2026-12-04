"""Client minimal de l'API Prowlarr."""

from __future__ import annotations

from typing import Any, Optional

import httpx


class ProwlarrError(RuntimeError):
    """Erreur côté Prowlarr."""


class ProwlarrClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 10.0,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ProwlarrClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def search(self, query: str, limit: int = 100) -> list[dict[str, Any]]:
        response = self._client.get(
            "/api/v1/search",
            params={"query": query, "type": "search", "limit": limit},
            headers={"X-Api-Key": self._api_key, "Accept": "application/json"},
        )
        if response.status_code != 200:
            raise ProwlarrError(f"search: HTTP {response.status_code}")
        payload = response.json()
        # Prowlarr renvoie une liste ; certaines versions enveloppent dans
        # {"releases": [...]}.
        if isinstance(payload, dict):
            payload = payload.get("releases") or payload.get("results") or []
        return list(payload or [])

    # -- vivacité ----------------------------------------------------------
    def _get_json(
        self, path: str, timeout: Optional[float] = None
    ) -> Any:
        response = self._client.get(
            path,
            headers={"X-Api-Key": self._api_key, "Accept": "application/json"},
            timeout=timeout if timeout is not None else self._timeout,
        )
        response.raise_for_status()
        return response.json()

    def status(self, timeout: Optional[float] = None) -> dict[str, Any]:
        """``GET /api/v1/system/status`` : version et état de l'instance."""
        payload = self._get_json("/api/v1/system/status", timeout=timeout)
        return dict(payload or {})

    def health(self, timeout: Optional[float] = None) -> list[dict[str, Any]]:
        """``GET /api/v1/health`` : alertes indexeurs/applications."""
        payload = self._get_json("/api/v1/health", timeout=timeout)
        return list(payload or [])

