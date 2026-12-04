"""Application FastAPI de dl-hub (lot 1 : socle torrent)."""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlparse

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from app.clients.jdownloader import (
    JDownloaderClient,
    JDownloaderError,
    JDownloaderNotConsumed,
)
from app.clients.prowlarr import ProwlarrClient
from app.clients.qbittorrent import QbitClient
from app.config import Settings
from app.health import watch_dir_problem
from app.history import DuplicateDownload, History
from app.maintenance.liveness import LivenessChecker
from app.maintenance.plugins import PluginRefresher
from app.maintenance.scheduler import JobState, MaintenanceScheduler
from app.models import (
    GrabRequest,
    GrabResponse,
    Result,
    SearchRequest,
    canonical_info_hash,
    normalize_download_url,
    normalize_title,
    normalize_url,
)
from app.router import DdlRouter, RouteError, TorrentRouter
from app.sources.base import SourceRegistry
from app.sources.ddl import DDL_SOURCES
from app.sources.ddl.base import is_ddl_page_url
from app.sources.prowlarr import ProwlarrSource
from app.sources.cpasbien import CpasbienSource
from app.sources.oxtorrent import OxtorrentSource
from app.sources.qbit_plugins import QbitPluginsSource
from app.web import create_web_router

MAX_CATALOG = 1000

logger = logging.getLogger("dlhub")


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
        if result.kind == "ddl":
            # Un même film existe sur plusieurs sites DDL : la fusion se fait
            # sur l'URL du lien (ou de la fiche), jamais sur le titre seul.
            keys = [
                f"ddl:{normalize_download_url(result.url)}",
                f"ddl-page:{normalize_download_url(result.page_url)}",
            ]
            keys = [key for key in keys if not key.endswith(":None")]
        elif result.info_hash:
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


def _package_from_url(url: str) -> str:
    """Nom de paquet lisible déduit d'une URL directe (dernier segment)."""
    parsed = urlparse(url)
    segment = unquote(parsed.path.rstrip("/").split("/")[-1]) if parsed.path else ""
    if segment and "." in segment:
        segment = segment.rsplit(".", 1)[0]
    return segment.strip()[:120]


def _apply_filters(results: list[Result], request: SearchRequest) -> list[Result]:
    selected = []
    for result in results:
        if request.kind and result.kind != request.kind:
            continue
        if request.min_seeders is not None and result.kind != "ddl":
            if (result.seeders or 0) < request.min_seeders:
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


def _maintenance_token_ok(authorization: Optional[str], expected: str) -> bool:
    """Vérifie ``Authorization: Bearer <jeton>`` à temps constant."""
    if not authorization:
        return False
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return False
    return secrets.compare_digest(value.strip(), expected)


def create_app(
    settings: Optional[Settings] = None,
    *,
    page_fetcher: Optional[Callable[[str], str]] = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    # Signalé aussi par l'entrypoint dans le conteneur ; ici pour un lancement
    # direct (python -m app.main) et pour garder la trace dans les logs.
    if settings.ddl_enabled:
        watch_problem = watch_dir_problem(settings.jd_watch_dir)
        if watch_problem:
            logger.warning("%s", watch_problem)
    ddl_names = [(source.name, "ddl") for source in DDL_SOURCES] if settings.ddl_enabled else []
    scraped_names = [
        (name, "torrent")
        for name, enabled in (
            ("cpasbien", settings.cpasbien_enabled),
            ("oxtorrent", settings.oxtorrent_enabled),
        )
        if enabled
    ]
    registry = SourceRegistry(
        [("qbit_plugins", "torrent"), ("prowlarr", "torrent"), *scraped_names, *ddl_names]
    )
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
    if settings.cpasbien_enabled:
        sources.append(CpasbienSource(registry, configured=True))
    if settings.oxtorrent_enabled:
        sources.append(OxtorrentSource(registry, configured=True))
    if settings.ddl_enabled:
        sources.extend(source_cls(registry, configured=True) for source_cls in DDL_SOURCES)
    for source in sources:
        if source.state.configured and source.state.status == "disabled":
            source.state.status = "unknown"

    router = TorrentRouter(
        qbit_client or QbitClient("http://127.0.0.1:1", "", "", timeout=1.0),
        savepath=settings.savepath,
        category=settings.category,
        page_fetcher=page_fetcher,
        page_timeout=settings.http_timeout,
    )
    jd_client = JDownloaderClient(
        settings.jd_watch_dir, consume_timeout=settings.jd_consume_timeout
    )
    ddl_router = DdlRouter(jd_client, consume_timeout=settings.jd_consume_timeout)

    catalog: "OrderedDict[str, Result]" = OrderedDict()
    catalog_lock = threading.Lock()

    # --- maintenance (lot 3) ----------------------------------------------
    liveness = LivenessChecker(
        sources,
        query=settings.probe_query,
        timeout=settings.probe_timeout,
        min_results=settings.probe_min_results,
    )
    plugin_refresher: Optional[PluginRefresher] = None
    if qbit_client is not None:
        plugin_refresher = PluginRefresher(
            qbit_client,
            settings.plugin_sources,
            timeout=settings.probe_timeout,
            verify_timeout=max(2.0, settings.probe_timeout / 2),
        )
    scheduler: Optional[MaintenanceScheduler] = None
    if settings.maintenance_enabled:
        scheduler = MaintenanceScheduler(
            {
                "liveness": JobState(
                    "liveness", settings.liveness_interval_hours * 3600.0, liveness.run
                ),
                "plugins": JobState(
                    "plugins",
                    settings.plugin_refresh_interval_hours * 3600.0,
                    plugin_refresher.refresh if plugin_refresher else None,
                ),
            }
        )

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
        if scheduler is not None:
            await scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                await scheduler.stop()
            if qbit_client is not None:
                qbit_client.close()
            if prowlarr_client is not None:
                prowlarr_client.close()
            for source in sources:
                close = getattr(source, "close", None)
                if callable(close):
                    close()

    app = FastAPI(title="dl-hub", version="0.5.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.history = history
    app.state.sources = sources
    app.state.router = router
    app.state.ddl_router = ddl_router

    @app.get("/api/health")
    @app.get("/health", deprecated=True)
    def health() -> dict[str, Any]:
        """Rapport d'état complet, toujours en HTTP 200 (compatibilité).

        Les clients existants (README, cron) lisent ``status`` et ``sources``
        dans le corps : les faire dépendre d'un code 503 les casserait. La
        sonde Docker utilise ``/api/readyz`` ; ``/health`` reste un alias
        déprécié.
        """
        states = {state.name: state.as_dict() for state in registry.all()}
        configured = [s for s in registry.all() if s.configured]
        degraded = any(s.status in ("error", "degraded") for s in configured)
        return {
            "status": "degraded" if degraded else "ok",
            "version": "0.5.0",
            "sources": states,
            "maintenance": scheduler.status() if scheduler is not None else {"enabled": False},
        }

    @app.get("/api/readyz")
    @app.get("/readyz", deprecated=True)
    def readyz() -> JSONResponse:
        """Sonde de disponibilité : 503 dès qu'une dépendance critique manque.

        Deux causes de ``not-ready`` :

        - une source configurée est en ``error`` ou ``degraded`` (qBittorrent
          ou Prowlarr injoignable, recherche cassée) ;
        - le dossier de veille JDownloader est configuré, le DDL est actif, et
          ce n'est pas un vrai point de montage : les ``.crawljob`` seraient
          écrits dans la couche éphémère puis perdus.

        Une source configurée mais jamais sondée (``unknown``) ne bloque pas :
        le premier démarrage doit rester possible. C'est cette route que le
        HEALTHCHECK de l'image interroge.
        """
        problems: list[str] = []
        for state in registry.all():
            if state.configured and state.status in ("error", "degraded"):
                problems.append(f"source {state.name}: {state.status}")
        if settings.ddl_enabled:
            problem = watch_dir_problem(settings.jd_watch_dir)
            if problem:
                problems.append(problem)
        body: dict[str, Any] = {
            "status": "ready" if not problems else "not-ready",
            "version": "0.5.0",
            "problems": problems,
            "sources": {state.name: state.as_dict() for state in registry.all()},
        }
        return JSONResponse(body, status_code=200 if not problems else 503)

    @app.get("/api/sources")
    @app.get("/sources", deprecated=True)
    def list_sources() -> dict[str, Any]:
        return {"sources": [state.as_dict() for state in registry.all()]}

    @app.post("/api/maintenance/run")
    @app.post("/maintenance/run", deprecated=True)
    def run_maintenance(
        job: str = Query(default="all"),
        authorization: Optional[str] = Header(default=None),
    ) -> dict[str, Any]:
        """Lance une passe immédiatement (vivacité, plugins, ou les deux).

        Protégé par ``MAINTENANCE_TOKEN`` (en-tête ``Authorization: Bearer``).
        Sans jeton configuré, l'endpoint n'existe pas : ``404`` explicite plutôt
        qu'un déclencheur ouvert sur une application qui écoute ``0.0.0.0``.
        Sert au diagnostic et au cron Hermes ; ce n'est pas une alerte sortante.
        Une passe déjà en cours n'est jamais doublée : la réponse porte alors
        ``status: "busy"``.
        """
        if not settings.maintenance_token:
            raise HTTPException(status_code=404, detail="Not Found")
        if not _maintenance_token_ok(authorization, settings.maintenance_token):
            raise HTTPException(
                status_code=401,
                detail="jeton de maintenance requis (Authorization: Bearer)",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if scheduler is None:
            raise HTTPException(status_code=503, detail="maintenance désactivée")
        if job == "all":
            return {
                "status": "ok",
                "jobs": {name: scheduler.run_now(name) for name in scheduler.jobs},
            }
        if job not in scheduler.jobs:
            raise HTTPException(status_code=400, detail=f"job inconnu: {job}")
        return scheduler.run_now(job)

    def run_search(request: SearchRequest) -> dict[str, Any]:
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

    @app.post("/api/search")
    @app.post("/search", deprecated=True)
    def search(request: SearchRequest) -> dict[str, Any]:
        """Recherche agrégée (API JSON, comportement inchangé)."""
        return run_search(request)

    def _duplicate_ddl(existing: dict[str, Any], result_id: str) -> GrabResponse:
        return GrabResponse(
            status="duplicate",
            result_id=result_id,
            title=existing["title"],
            kind="ddl",
            target=existing["target"],
            added_at=existing["added_at"],
            message=f"déjà envoyé le {existing['added_at']}",
        )

    def _grab_ddl(
        url: str,
        *,
        result_id: str,
        title: str,
        source: str,
        package_name: str,
    ) -> GrabResponse:
        normalized = normalize_download_url(url) or url
        key = f"ddl:{normalized}"
        existing = history.has_duplicate(key)
        if existing is not None:
            return _duplicate_ddl(existing, result_id)

        try:
            routed = ddl_router.grab(
                url,
                package_name=package_name,
                comment=f"dl-hub {result_id}",
            )
        except JDownloaderNotConsumed as exc:
            # Le fichier a bien été écrit mais JDownloader ne l'a pas pris :
            # l'envoi est enregistré en échec, jamais en succès.
            try:
                history.record(
                    hash=key,
                    title=title or package_name,
                    source=source,
                    kind="ddl",
                    target=ddl_router.name,
                    status="failed",
                )
            except DuplicateDownload:
                pass
            raise HTTPException(status_code=502, detail=f"JDownloader: {exc}") from exc
        except JDownloaderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            row = history.record(
                hash=key,
                title=title or package_name,
                source=source,
                kind="ddl",
                target=routed["target"],
                status="added",
            )
        except DuplicateDownload as exc:
            return _duplicate_ddl(exc.existing, result_id)

        return GrabResponse(
            status="added",
            result_id=result_id,
            title=row["title"],
            kind="ddl",
            target=row["target"],
            added_at=row["added_at"],
            path=routed.get("path"),
        )

    def do_grab(request: GrabRequest) -> GrabResponse:
        if not request.url and not request.result_id:
            raise HTTPException(status_code=400, detail="fournir result_id ou url")
        # 1) URL DDL fournie directement : routage JDownloader sans recherche.
        if request.url:
            if is_ddl_page_url(request.url):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "URL refusée : c'est une page de site DDL, pas un lien de "
                        "téléchargement. Utiliser le lien dl-protect de la fiche."
                    ),
                )
            normalized = normalize_download_url(request.url) or request.url
            digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]
            package_name = _package_from_url(request.url) or f"dl-hub {digest}"
            return _grab_ddl(
                request.url,
                result_id=f"ddl-{digest}",
                title="",
                source="direct",
                package_name=package_name,
            )

        result = lookup(request.result_id)
        if result is None:
            raise HTTPException(status_code=404, detail="result_id inconnu : relancer une recherche")

        # 2) Résultat DDL issu d'une recherche : JDownloader + historique URL.
        if result.kind == "ddl":
            page_same_as_download = bool(result.page_url) and (
                normalize_download_url(result.url) == normalize_download_url(result.page_url)
            )
            if not result.url or page_same_as_download:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "résultat DDL sans lien de téléchargement réel "
                        "(la fiche d'origine n'a pas livré de lien dl-protect) : "
                        "grab refusé, aucun fichier n'a été écrit"
                    ),
                )
            return _grab_ddl(
                result.url,
                result_id=result.result_id,
                title=result.title,
                source=result.source,
                package_name=result.title,
            )

        # 3) Torrent : comportement inchangé du lot 1.
        if result.kind != "torrent":
            raise HTTPException(status_code=400, detail=f"kind non routable: {result.kind}")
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
                kind="torrent",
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
                kind="torrent",
                info_hash=result.info_hash,
                target=exc.existing["target"],
                added_at=exc.existing["added_at"],
                message=f"déjà téléchargé le {exc.existing['added_at']}",
            )

        return GrabResponse(
            status="added",
            result_id=result.result_id,
            title=row["title"],
            kind="torrent",
            info_hash=result.info_hash or routed.get("hash") or None,
            target=row["target"],
            added_at=row["added_at"],
        )

    @app.post("/api/grab", response_model=GrabResponse)
    @app.post("/grab", response_model=GrabResponse, deprecated=True)
    def grab(request: GrabRequest) -> GrabResponse:
        """Envoi d'un résultat (API JSON, comportement inchangé)."""
        return do_grab(request)

    @app.get("/api/history")
    @app.get("/history", deprecated=True)
    def get_history(limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        rows = history.list(limit)
        return {"limit": limit, "count": len(rows), "downloads": rows}

    # Interface web (lot 5) : tout est monté sous /ui. L'API JSON est
    # canonique sous /api ; les anciens chemins restent des alias dépréciés
    # servis par les mêmes fonctions, avec des réponses identiques.
    app.include_router(
        create_web_router(
            registry=registry,
            history=history,
            search=run_search,
            grab=do_grab,
        )
    )

    return app


app = create_app()


def main() -> None:
    """Point d'entrée ``python -m app.main`` : honore ``PORT`` et ``HOST``."""
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
