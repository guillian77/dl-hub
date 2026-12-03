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
