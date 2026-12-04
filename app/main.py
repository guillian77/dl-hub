"""Application FastAPI de dl-hub (lot 1 : socle torrent)."""

from __future__ import annotations

import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query

from app.clients.prowlarr import ProwlarrClient
from app.clients.qbittorrent import QbitClient
from app.config import Settings
from app.history import DuplicateDownload, History
from app.models import (
    GrabRequest,
    GrabResponse,
    Result,
    SearchRequest,
    canonical_info_hash,
    normalize_title,
    normalize_url,
)
from app.router import RouteError, TorrentRouter
from app.sources.base import SourceRegistry
from app.sources.prowlarr import ProwlarrSource
from app.sources.qbit_plugins import QbitPluginsSource

MAX_CATALOG = 1000


def _relevance(query: str, title: str) -> float:
    tokens = [t for t in normalize_title(query).split() if t]
    if not tokens:
        return 0.0
    haystack = normalize_title(title)
    return sum(1 for token in tokens if token in haystack) / len(tokens)


def _dedupe(results: list[Result]) -> list[Result]:
    """Fusionne sur l'info-hash ; à défaut, sur le titre normalisé et l'URL.

    Le titre seul n'est jamais une clé de fusion : deux torrents d'info-hash
    différents restent deux résultats distincts, même à titre identique.
    """
    merged: list[Result] = []
    index: dict[str, int] = {}

    for result in results:
        if result.info_hash:
            keys = [f"hash:{canonical_info_hash(result.info_hash)}"]
        else:
            # Repli : ni aimant ni info-hash, la même release peut venir de
            # deux sources avec une casse ou une ponctuation différente.
            keys = [f"title:{normalize_title(result.title)}"]
            url_key = normalize_url(result.url)
            if url_key:
                keys.append(f"url:{url_key}")
        position = next((index[key] for key in keys if key in index), None)
        if position is None:
            for key in keys:
                index[key] = len(merged)
            merged.append(result)
            continue

        current = merged[position]
        # On conserve la version la mieux seedée, en récupérant l'aimant
        # ou l'info-hash manquant chez l'autre source.
        if (result.seeders or 0) > (current.seeders or 0):
            if not result.magnet and current.magnet:
                result.magnet = current.magnet
            if not result.info_hash and current.info_hash:
                result.info_hash = current.info_hash
            merged[position] = result
            current = result
        else:
            if not current.magnet and result.magnet:
                current.magnet = result.magnet
            if not current.info_hash and result.info_hash:
                current.info_hash = result.info_hash
        for key in keys:
            index.setdefault(key, position)
        if current.info_hash:
            index.setdefault(f"hash:{canonical_info_hash(current.info_hash)}", position)
    return merged


def _apply_filters(results: list[Result], request: SearchRequest) -> list[Result]:
    selected = []
    for result in results:
        if request.kind and result.kind != request.kind:
            continue
        if request.min_seeders is not None and (result.seeders or 0) < request.min_seeders:
            continue
        if request.max_size_gb is not None:
            if result.size is None or result.size > request.max_size_gb * 1024**3:
                continue
        if request.lang and (result.language or "").lower() != request.lang.lower():
            continue
        selected.append(result)
    return selected


def _sort(query: str, results: list[Result]) -> list[Result]:
    return sorted(
        results,
        key=lambda r: (_relevance(query, r.title), r.seeders or 0),
        reverse=True,
    )


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings.from_env()
    registry = SourceRegistry([("qbit_plugins", "torrent"), ("prowlarr", "torrent")])
    history = History(settings.db_path)

    qbit_client: Optional[QbitClient] = None
    if settings.qbit_configured:
        qbit_client = QbitClient(
            settings.qbit_url,
            settings.qbit_user,
            settings.qbit_pass,
            timeout=settings.http_timeout,
            add_timeout=settings.grab_timeout,
        )

    prowlarr_client: Optional[ProwlarrClient] = None
    if settings.prowlarr_configured:
        prowlarr_client = ProwlarrClient(
            settings.prowlarr_url,
            settings.prowlarr_api_key,
            timeout=settings.http_timeout,
        )

    sources = [
        QbitPluginsSource(registry, qbit_client, configured=settings.qbit_configured),
        ProwlarrSource(registry, prowlarr_client, configured=settings.prowlarr_configured),
    ]
    for source in sources:
        if source.state.configured:
            source.state.status = "unknown"

    router = TorrentRouter(
        qbit_client or QbitClient("http://127.0.0.1:1", "", "", timeout=1.0),
        savepath=settings.savepath,
        category=settings.category,
    )

    catalog: "OrderedDict[str, Result]" = OrderedDict()
    catalog_lock = threading.Lock()

    def remember(results: list[Result]) -> None:
        with catalog_lock:
            for result in results:
                catalog[result.result_id] = result
                catalog.move_to_end(result.result_id)
            while len(catalog) > MAX_CATALOG:
                catalog.popitem(last=False)

    def lookup(result_id: str) -> Optional[Result]:
        with catalog_lock:
            return catalog.get(result_id)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if qbit_client is not None:
            qbit_client.close()
        if prowlarr_client is not None:
            prowlarr_client.close()

    app = FastAPI(title="dl-hub", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.history = history
    app.state.sources = sources
    app.state.router = router

    @app.get("/health")
    def health() -> dict[str, Any]:
        states = {state.name: state.as_dict() for state in registry.all()}
        configured = [s for s in registry.all() if s.configured]
        degraded = any(s.status == "error" for s in configured)
        return {
            "status": "degraded" if degraded else "ok",
            "version": "0.1.0",
            "sources": states,
        }

    @app.get("/sources")
    def list_sources() -> dict[str, Any]:
        return {"sources": [state.as_dict() for state in registry.all()]}

    @app.post("/search")
    def search(request: SearchRequest) -> dict[str, Any]:
        filters = request.model_dump()
        if sources:
            with ThreadPoolExecutor(max_workers=len(sources)) as pool:
                futures = {source.name: pool.submit(source.search, request.query, filters) for source in sources}
                results: list[Result] = []
                for future in futures.values():
                    try:
                        results.extend(future.result(timeout=settings.search_timeout + 5))
                    except Exception:  # noqa: BLE001 - une source ne bloque jamais le reste
                        continue
        else:
            results = []

        merged = _dedupe(results)
        filtered = _apply_filters(merged, request)
        ordered = _sort(request.query, filtered)
        remember(ordered)
        return {
            "query": request.query,
            "count": len(ordered),
            "results": [result.model_dump() for result in ordered],
            "sources": {state.name: state.as_dict() for state in registry.all()},
        }

    @app.post("/grab", response_model=GrabResponse)
    def grab(request: GrabRequest) -> GrabResponse:
        result = lookup(request.result_id)
        if result is None:
            raise HTTPException(status_code=404, detail="result_id inconnu : relancer une recherche")
        if result.kind != "torrent":
            raise HTTPException(status_code=400, detail="cette version ne route que les torrents")
        if not (result.magnet or result.url):
            raise HTTPException(status_code=400, detail="résultat sans aimant ni URL de torrent")

        # Clé d'anti-doublon : l'info-hash du résultat, sinon l'identifiant de
        # résultat. Pour un résultat de plugin, le hash réel n'est connu
        # qu'après l'ajout (voir plus bas).
        key = result.info_hash or result.result_id
        existing = history.has_duplicate(key)
        if existing is not None:
            return GrabResponse(
                status="duplicate",
                result_id=result.result_id,
                title=existing["title"],
                info_hash=result.info_hash,
                target=existing["target"],
                added_at=existing["added_at"],
                message=f"déjà téléchargé le {existing['added_at']}",
            )

        try:
            routed = router.grab(result)
        except RouteError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - erreur downloader exposée proprement
            raise HTTPException(status_code=502, detail=f"qBittorrent: {exc}") from exc

        try:
            row = history.record(
                hash=key,
                title=result.title,
                source=result.source,
                kind=result.kind,
                target=routed["target"],
                status="added",
            )
        except DuplicateDownload as exc:
            return GrabResponse(
                status="duplicate",
                result_id=result.result_id,
                title=exc.existing["title"],
                info_hash=result.info_hash,
                target=exc.existing["target"],
                added_at=exc.existing["added_at"],
                message=f"déjà téléchargé le {exc.existing['added_at']}",
            )

        return GrabResponse(
            status="added",
            result_id=result.result_id,
            title=row["title"],
            info_hash=result.info_hash or routed.get("hash") or None,
            target=row["target"],
            added_at=row["added_at"],
        )

    @app.get("/history")
    def get_history(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        rows = history.list(limit)
        return {"limit": limit, "count": len(rows), "downloads": rows}

    return app


app = create_app()


def main() -> None:
    """Point d'entrée ``python -m app.main`` : honore ``PORT`` et ``HOST``."""
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
