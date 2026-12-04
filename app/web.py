"""Interface web de dl-hub : recherche, envoi, historique, état des sources.

Tout est monté sous le préfixe ``/ui``. L'API JSON existante n'est ni déplacée
ni modifiée : les pages consomment les mêmes fonctions internes que
``POST /search`` et ``POST /grab``, injectées par :func:`app.main.create_app`.

Rendu côté serveur avec Jinja2 (auto-échappement activé), aucune compilation
front, aucune dépendance JavaScript externe. Le seul script embarqué améliore
le clic « Prendre » (mise à jour du statut sans rechargement) ; sans lui, le
formulaire classique fonctionne et renvoie une page de résultat.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.models import GrabRequest, GrabResponse, SearchRequest, normalize_download_url
from app.sources.base import SourceRegistry

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

KIND_LABELS = {"torrent": "Torrent", "ddl": "DDL"}
LANGUAGE_LABELS = {"fr": "Français", "en": "Anglais"}
STATUS_LABELS = {
    "added": "Ajouté",
    "duplicate": "Déjà présent",
    "failed": "Échec",
    "completed": "Terminé",
    "error": "Erreur",
    "ok": "OK",
    "degraded": "Dégradé",
    "disabled": "Désactivée",
    "unknown": "Jamais vérifiée",
}
# Classe CSS associée au statut (une couleur par famille, pas une par état).
STATUS_TONES = {
    "added": "ok",
    "completed": "ok",
    "ok": "ok",
    "duplicate": "warn",
    "degraded": "warn",
    "unknown": "warn",
    "failed": "bad",
    "error": "bad",
    "disabled": "muted",
}


def _environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(default=True, default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["human_size"] = human_size
    env.filters["human_time"] = human_time
    env.filters["language"] = lambda value: LANGUAGE_LABELS.get(value or "", value or "—")
    env.filters["kind_label"] = lambda value: KIND_LABELS.get(value or "", value or "—")
    env.filters["status_label"] = lambda value: STATUS_LABELS.get(value or "", value or "—")
    env.filters["tone"] = lambda value: STATUS_TONES.get(value or "", "muted")

    def dash(value: Any) -> str:
        return "—" if value in (None, "") else str(value)

    env.filters["dash"] = dash
    return env


def _render(name: str, **context: Any) -> HTMLResponse:
    template = _environment().get_template(name)
    return HTMLResponse(template.render(**context))


def human_size(value: Optional[int]) -> str:
    """Taille lisible en unités décimales (Go/Mo/Ko), sans zéro inutile."""
    if value is None:
        return "—"
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    if size < 0:
        return "—"
    if size >= 1_000_000_000:
        return f"{size / 1_000_000_000:.2f} Go".replace(".", ",")
    if size >= 1_000_000:
        text = f"{size / 1_000_000:.1f}".replace(".", ",")
        return f"{text.removesuffix(',0')} Mo"
    if size >= 1_000:
        text = f"{size / 1_000:.1f}".replace(".", ",")
        return f"{text.removesuffix(',0')} Ko"
    return f"{int(size)} o"


def human_time(value: Optional[str]) -> str:
    """Horodatage ISO en date locale lisible (UTC affiché explicitement)."""
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%d/%m/%Y %H:%M")


def grab_problem(result: dict[str, Any]) -> Optional[str]:
    """Raison pour laquelle ``/grab`` refuserait ce résultat, ou ``None``.

    Reprend exactement les règles de ``app.main`` : un torrent a besoin d'un
    aimant ou d'une URL, un résultat DDL d'un lien réel distinct de sa fiche.
    """
    kind = result.get("kind")
    if kind == "torrent":
        if result.get("magnet") or result.get("url"):
            return None
        return "Aucun aimant ni lien .torrent : envoi impossible."
    if kind == "ddl":
        url = result.get("url")
        page_url = result.get("page_url")
        if not url:
            return "Fiche sans lien de téléchargement réel : envoi impossible."
        if page_url and normalize_download_url(url) == normalize_download_url(page_url):
            return "Fiche sans lien de téléchargement réel : envoi impossible."
        return None
    return f"Type non envoyable ({kind or 'inconnu'})."


# Seuls ces schémas peuvent devenir un lien de fiche. ``magnet:``,
# ``javascript:``, ``data:`` et consorts sont écartés avant le rendu.
_PAGE_SCHEMES = {"http", "https"}

# Un ``url`` sans ``page_url`` n'est utilisé comme fiche que s'il ne s'agit
# visiblement pas d'un fichier ou d'un lien de téléchargement direct.
_DIRECT_LINK_SUFFIXES = (
    ".torrent", ".zip", ".rar", ".7z", ".iso", ".mkv", ".mp4", ".avi",
    ".wmv", ".mp3", ".flac", ".m4a", ".pdf", ".exe", ".nfo", ".srt", ".ass",
)
_DIRECT_LINK_MARKERS = ("dl-protect",)

# Caractères refusés dans une URL de fiche : guillemets, chevrons, espace et
# contrôles. Une URL légitime les percent-encode ; leur présence brute est le
# signe d'une valeur forgée, on ne produit alors aucun lien.
_FORBIDDEN_URL_CHARS = set('"\'<>`') | {" ", "\t", "\r", "\n"}


def _http_page_url(value: Any) -> Optional[str]:
    """URL de fiche utilisable en ``href``, ou ``None``.

    Rejette tout ce qui n'est pas une URL http(s) absolue dotée d'un hôte :
    aimants, liens relatifs, schémas actifs (``javascript:``, ``data:``) et
    valeurs contenant un caractère de contrôle ou de quoting HTML. La valeur
    d'origine est renvoyée telle quelle (pas de normalisation d'une URL
    signée) ; le gabarit se charge de l'échappement HTML.
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
        return None
    if any(char in _FORBIDDEN_URL_CHARS for char in candidate):
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in _PAGE_SCHEMES or not parsed.netloc:
        return None
    return candidate


def _looks_like_direct_download(url: str) -> bool:
    """Vrai pour un lien de fichier ou un lien de téléchargement direct."""
    parsed = urlsplit(url)
    path = parsed.path.lower()
    if path.endswith(_DIRECT_LINK_SUFFIXES):
        return True
    lowered = f"{parsed.netloc.lower()}{path}"
    return any(marker in lowered for marker in _DIRECT_LINK_MARKERS)


def page_link(result: dict[str, Any]) -> Optional[str]:
    """Lien vers la fiche d'origine, ou ``None`` s'il n'y a pas de page.

    Priorité à ``page_url`` (la fiche), puis à ``url`` quand c'est une page
    http(s) et non un aimant ou un lien de téléchargement direct.
    """
    page = _http_page_url(result.get("page_url"))
    if page:
        return page
    url = _http_page_url(result.get("url"))
    if not url or _looks_like_direct_download(url):
        return None
    return url


def _decorate(result: dict[str, Any]) -> dict[str, Any]:
    problem = grab_problem(result)
    return {
        **result,
        "grabable": problem is None,
        "grab_problem": problem,
        "page_link": page_link(result),
        "site_label": (result.get("engine") or "").strip() or (result.get("source") or "—"),
        "size_h": human_size(result.get("size")),
        "seeders_h": "—" if result.get("seeders") is None else str(result["seeders"]),
        "language_h": LANGUAGE_LABELS.get(result.get("language") or "", result.get("language") or "—"),
        "kind_h": KIND_LABELS.get(result.get("kind") or "", result.get("kind") or "—"),
    }


def _search_page(
    *,
    query: str,
    kind: str,
    min_seeders: Optional[int],
    lang: str,
    results: Optional[list[dict[str, Any]]] = None,
    error: Optional[str] = None,
    count: int = 0,
    sources: Optional[list[dict[str, Any]]] = None,
) -> HTMLResponse:
    return _render(
        "index.html",
        active="search",
        query=query,
        filters={"kind": kind, "min_seeders": min_seeders, "lang": lang},
        results=results,
        error=error,
        count=count,
        sources=sources or [],
        searched=results is not None,
    )


def _grab_fragment(grab: GrabResponse) -> HTMLResponse:
    status = grab.status or "error"
    return _render("_grab_status.html", grab=grab, status=status)


def create_web_router(
    *,
    registry: SourceRegistry,
    history: Any,
    search: Callable[[SearchRequest], dict[str, Any]],
    grab: Callable[[GrabRequest], GrabResponse],
) -> APIRouter:
    """Construit le routeur d'interface, monté par ``app.main`` sous ``/ui``."""
    router = APIRouter(prefix="/ui", tags=["ui"])

    @router.get("", response_class=HTMLResponse)
    @router.get("/", response_class=HTMLResponse)
    def home() -> HTMLResponse:
        return _search_page(query="", kind="", min_seeders=None, lang="")

    @router.get("/search", response_class=HTMLResponse)
    def search_page(
        q: str = Query(default=""),
        kind: str = Query(default=""),
        min_seeders: Optional[str] = Query(default=None),
        lang: str = Query(default=""),
    ) -> HTMLResponse:
        query = (q or "").strip()
        min_value: Optional[int] = None
        if min_seeders not in (None, ""):
            try:
                min_value = max(0, int(min_seeders))
            except (TypeError, ValueError):
                return _search_page(
                    query=query,
                    kind=kind,
                    min_seeders=None,
                    lang=lang,
                    results=[],
                    error="Filtre « seeders minimum » invalide : nombre entier attendu.",
                )
        if not query:
            return _search_page(query="", kind=kind, min_seeders=min_value, lang=lang)
        try:
            payload = search(
                SearchRequest(
                    query=query,
                    kind=kind or None,
                    min_seeders=min_value,
                    lang=lang or None,
                )
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - une source cassée ne doit pas faire un 500
            return _search_page(
                query=query,
                kind=kind,
                min_seeders=min_value,
                lang=lang,
                results=[],
                error=f"Recherche impossible : {type(exc).__name__}: {exc}",
            )
        results = [_decorate(item) for item in payload.get("results", [])]
        states = [dict(state) for state in payload.get("sources", {}).values()]
        return _search_page(
            query=query,
            kind=kind,
            min_seeders=min_value,
            lang=lang,
            results=results,
            count=len(results),
            sources=states,
        )

    @router.post("/grab", response_class=HTMLResponse)
    async def grab_result(request: Request) -> HTMLResponse:
        # Formulaire urlencodé uniquement : pas de dépendance python-multipart.
        body = (await request.body()).decode("utf-8", "replace")
        values = parse_qs(body, keep_blank_values=True)
        result_id = str((values.get("result_id") or [""])[0]).strip()
        if not result_id:
            error = GrabResponse(
                status="error", result_id="", message="Aucun résultat sélectionné."
            )
            return _grab_outcome(request, error)
        try:
            outcome = grab(GrabRequest(result_id=result_id.strip()))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            return _grab_outcome(
                request,
                GrabResponse(status="error", result_id=result_id, message=detail),
            )
        except Exception as exc:  # noqa: BLE001 - erreur d'envoi affichée, jamais un 500
            return _grab_outcome(
                request,
                GrabResponse(
                    status="error",
                    result_id=result_id,
                    message=f"{type(exc).__name__}: {exc}",
                ),
            )
        return _grab_outcome(request, outcome)

    def _grab_outcome(request: Request, outcome: GrabResponse) -> HTMLResponse:
        if request.headers.get("x-dlhub-fragment") == "1":
            response = _grab_fragment(outcome)
        else:
            # Sans JavaScript : page complète avec le statut et un retour.
            response = _render(
                "grab.html", active="search", grab=outcome, status=outcome.status or "error"
            )
        response.headers["X-Dlhub-Status"] = outcome.status or "error"
        return response

    @router.get("/history", response_class=HTMLResponse)
    def history_page(limit: int = Query(default=30, ge=1, le=200)) -> HTMLResponse:
        rows = [dict(row) for row in history.list(limit)]
        return _render("history.html", active="history", rows=rows, limit=limit)

    @router.get("/sources", response_class=HTMLResponse)
    def sources_page() -> HTMLResponse:
        states = [state.as_dict() for state in registry.all()]
        return _render("sources.html", active="sources", sources=states)

    return router
