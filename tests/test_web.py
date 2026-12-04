"""Tests de l'interface web (lot 5) : pages sous /ui, rendu serveur, /grab.

L'interface est montée sous le préfixe ``/ui`` : aucune route racine n'est
ajoutée et l'API JSON existante (``/search``, ``/grab``, ``/history``,
``/sources``) garde exactement ses chemins et ses réponses. Ces tests le
vérifient explicitement.

Aucun accès réseau : la recherche et l'envoi sont des fonctions injectées.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Optional

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-web-import-"), "import.db")
)

import pytest  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.history import History  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import GrabRequest, GrabResponse, Result, SearchRequest  # noqa: E402
from app.sources.base import SourceRegistry  # noqa: E402
from app.web import create_web_router, grab_problem, human_size, page_link  # noqa: E402


# ---------------------------------------------------------------------------
# Jeu de données et application de test
# ---------------------------------------------------------------------------


def result(title: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "title": title,
        "source": "prowlarr",
        "kind": "torrent",
        "size": 4_200_000_000,
        "seeders": 12,
        "quality": "1080p",
        "language": "fr",
        "url": "https://exemple.test/fichier.torrent",
        "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
    }
    values.update(overrides)
    return Result(**values).model_dump()


class WebFixture:
    """Petite application FastAPI montant uniquement le routeur web."""

    def __init__(self) -> None:
        self.registry = SourceRegistry([("qbit_plugins", "torrent"), ("prowlarr", "torrent")])
        for state in self.registry.all():
            state.configured = True
            state.status = "ok"
            state.last_checked = "2026-12-04T09:30:00+00:00"
            state.last_latency_ms = 120
            state.last_result_count = 3
        self.history = History(str(Path(tempfile.mkdtemp(prefix="dlhub-web-")) / "history.db"))
        self.results: list[dict[str, Any]] = []
        self.grabs: dict[str, Any] = {}
        self.last_search: Optional[SearchRequest] = None
        self.last_grab: Optional[GrabRequest] = None

        app = FastAPI()
        app.include_router(
            create_web_router(
                registry=self.registry,
                history=self.history,
                search=self._search,
                grab=self._grab,
            )
        )
        self.app = app
        self.client = TestClient(app)

    def _search(self, request: SearchRequest) -> dict[str, Any]:
        self.last_search = request
        return {
            "query": request.query,
            "count": len(self.results),
            "results": self.results,
            "sources": {state.name: state.as_dict() for state in self.registry.all()},
        }

    def _grab(self, request: GrabRequest) -> GrabResponse:
        self.last_grab = request
        outcome = self.grabs.get(request.result_id)
        if outcome is None:
            raise HTTPException(status_code=404, detail="result_id inconnu : relancer une recherche")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def web() -> WebFixture:
    return WebFixture()


# ---------------------------------------------------------------------------
# Contrat de préfixe : tout sous /ui, API JSON intacte
# ---------------------------------------------------------------------------


def test_toutes_les_routes_de_l_interface_sont_sous_ui(tmp_path: Path) -> None:
    router = create_web_router(
        registry=SourceRegistry([("prowlarr", "torrent")]),
        history=History(str(tmp_path / "routes.db")),
        search=lambda request: {"query": request.query, "count": 0, "results": [], "sources": {}},
        grab=lambda request: GrabResponse(status="added", result_id=request.result_id),
    )
    interface = {route.path for route in router.routes}
    assert interface, "aucune route d'interface détectée"
    hors_prefixe = sorted(path for path in interface if not path.startswith("/ui"))
    assert not hors_prefixe, f"route(s) d'interface hors /ui : {hors_prefixe}"
    for attendu in ("/ui", "/ui/search", "/ui/grab", "/ui/history", "/ui/sources"):
        assert attendu in interface, f"route manquante : {attendu}"


def _settings(tmp_path: Path):
    from app.config import Settings

    return Settings(
        qbit_url="",
        qbit_user="",
        qbit_pass="",
        prowlarr_url="",
        prowlarr_api_key="",
        db_path=str(tmp_path / "dlhub.sqlite3"),
        port=8089,
        savepath="/downloads",
        category="dl-hub",
        http_timeout=5.0,
        search_timeout=5.0,
        grab_timeout=0.5,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
    )


def test_api_json_inchangee_et_pages_html_distinctes(tmp_path: Path) -> None:
    """`/history` reste du JSON ; `/ui/history` est une page HTML."""
    client = TestClient(create_app(_settings(tmp_path)))
    api = client.get("/history")
    assert api.status_code == 200
    assert api.headers["content-type"].startswith("application/json")
    assert "downloads" in api.json()

    page = client.get("/ui/history")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")

    assert client.get("/sources").headers["content-type"].startswith("application/json")
    assert client.get("/ui/sources").headers["content-type"].startswith("text/html")


def test_aucune_route_racine_ajoutee(tmp_path: Path) -> None:
    client = TestClient(create_app(_settings(tmp_path)))
    assert client.get("/").status_code == 404


# ---------------------------------------------------------------------------
# Page de recherche et rendu des résultats
# ---------------------------------------------------------------------------


def test_page_recherche_contient_le_formulaire(web: WebFixture) -> None:
    response = web.client.get("/ui")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    body = response.text
    assert "<form" in body
    assert 'name="q"' in body
    assert 'name="kind"' in body
    assert 'name="min_seeders"' in body


def test_recherche_affiche_les_resultats(web: WebFixture) -> None:
    web.results = [result("Dune Part Two 2024 MULTI 1080p")]
    response = web.client.get("/ui/search", params={"q": "dune", "kind": "torrent", "min_seeders": 5})
    assert response.status_code == 200
    body = response.text
    assert "Dune Part Two 2024 MULTI 1080p" in body
    assert "12" in body  # seeders
    assert "Go" in body  # taille lisible
    assert "prowlarr" in body
    assert "1080p" in body
    assert "Français" in body
    assert "Prendre" in body
    assert web.last_search is not None
    assert web.last_search.kind == "torrent"
    assert web.last_search.min_seeders == 5


def test_titre_echappe_jamais_de_html_brut(web: WebFixture) -> None:
    web.results = [result("Dune <script>alert('x')</script> & comparses")]
    body = web.client.get("/ui/search", params={"q": "dune"}).text
    assert "<script>alert" not in body
    assert "&lt;script&gt;alert" in body
    assert "&amp; comparses" in body


def test_resultat_non_grabable_desactive_avec_explication(web: WebFixture) -> None:
    web.results = [
        result(
            "Film sans lien réel",
            kind="ddl",
            source="zone_telechargement",
            url="https://site.test/film/123",
            page_url="https://site.test/film/123",
            magnet=None,
            info_hash=None,
            seeders=None,
            quality=None,
            size=None,
        )
    ]
    body = web.client.get("/ui/search", params={"q": "film", "kind": "ddl"}).text
    assert "Film sans lien réel" in body
    assert "disabled" in body
    assert "lien de téléchargement" in body
    # Aucun formulaire d'envoi pour cette ligne.
    assert 'action="/ui/grab"' not in body


def test_resultat_torrent_sans_lien_non_grabable() -> None:
    payload = result("Torrent vide", magnet=None, url="", info_hash=None)
    assert grab_problem(payload)
    assert grab_problem(result("OK")) is None
    assert grab_problem(result("DDL ok", kind="ddl", url="https://x.test/dl/1", page_url="https://x.test/f/1")) is None


def test_recherche_vide_ne_casse_pas(web: WebFixture) -> None:
    response = web.client.get("/ui/search", params={"q": ""})
    assert response.status_code == 200
    assert web.last_search is None


def test_erreur_de_recherche_affichee_sans_500(web: WebFixture) -> None:
    def boom(request: SearchRequest) -> dict[str, Any]:
        raise RuntimeError("source explosée")

    app = FastAPI()
    app.include_router(
        create_web_router(
            registry=web.registry, history=web.history, search=boom, grab=web._grab
        )
    )
    response = TestClient(app).get("/ui/search", params={"q": "dune"})
    assert response.status_code == 200
    assert "explos" in response.text


# ---------------------------------------------------------------------------
# Colonne « Page » : lien vers la fiche d'origine (lot 5, issue #52)
# ---------------------------------------------------------------------------


def test_colonne_page_lien_fiche_avec_nom_du_moteur(web: WebFixture) -> None:
    web.results = [
        result(
            "Dune Part Two 2024 MULTI 1080p",
            page_url="https://fiche.test/dune-part-two-2024",
            engine="eztv",
        )
    ]
    body = web.client.get("/ui/search", params={"q": "dune"}).text
    assert "<th>Page</th>" in body
    assert 'href="https://fiche.test/dune-part-two-2024"' in body
    assert 'target="_blank"' in body
    assert 'rel="noopener noreferrer"' in body
    assert ">eztv</a>" in body


def test_page_utilise_page_url_et_pas_le_lien_ddl_direct(web: WebFixture) -> None:
    web.results = [
        result(
            "Film DDL",
            kind="ddl",
            source="zone_telechargement",
            url="https://dl-protect.link/abc123",
            page_url="https://zone-telechargement.test/film/42",
            magnet=None,
            info_hash=None,
            seeders=None,
        )
    ]
    body = web.client.get("/ui/search", params={"q": "film", "kind": "ddl"}).text
    assert 'href="https://zone-telechargement.test/film/42"' in body
    assert "dl-protect.link" not in body
    assert ">zone_telechargement</a>" in body


def test_aimant_sans_page_n_affiche_aucun_lien(web: WebFixture) -> None:
    web.results = [
        result(
            "Torrent sans fiche",
            url="magnet:?xt=urn:btih:" + "b" * 40,
            magnet="magnet:?xt=urn:btih:" + "b" * 40,
            page_url=None,
            engine="torrentgalaxy",
        )
    ]
    body = web.client.get("/ui/search", params={"q": "torrent"}).text
    assert "Torrent sans fiche" in body
    assert "magnet:" not in body
    assert "<th>Page</th>" in body
    assert 'data-label="Page"' in body


def test_lien_direct_sans_page_n_affiche_aucun_lien(web: WebFixture) -> None:
    web.results = [
        result(
            "Torrent direct",
            url="https://cdn.test/fichiers/film.torrent",
            magnet=None,
            info_hash=None,
            page_url=None,
            engine="limetorrents",
        ),
        result(
            "DDL direct",
            kind="ddl",
            source="extreme_down",
            url="https://dl-protect.link/xyz",
            magnet=None,
            info_hash=None,
            page_url=None,
            seeders=None,
        ),
    ]
    body = web.client.get("/ui/search", params={"q": "film"}).text
    assert 'href="https://cdn.test/fichiers/film.torrent"' not in body
    assert 'href="https://dl-protect.link/xyz"' not in body
    assert ">limetorrents</a>" not in body


def test_engine_absent_retombe_sur_source(web: WebFixture) -> None:
    web.results = [
        result("Sans moteur", page_url="https://fiche.test/sans-moteur", engine=None)
    ]
    body = web.client.get("/ui/search", params={"q": "sans"}).text
    assert 'href="https://fiche.test/sans-moteur"' in body
    assert ">prowlarr</a>" in body


def test_page_url_non_http_ou_avec_guillemets_jamais_active(web: WebFixture) -> None:
    web.results = [
        result("Script", page_url="javascript:alert(1)", url="", magnet=None, info_hash=None),
        result(
            "Guillemets",
            page_url='https://fiche.test/a" onmouseover="alert(1)',
            url="",
            magnet=None,
            info_hash=None,
        ),
    ]
    body = web.client.get("/ui/search", params={"q": "x"}).text
    assert "javascript:" not in body
    assert 'href="javascript' not in body
    assert "fiche.test" not in body
    assert 'class="page-link"' not in body
    assert ">prowlarr</a>" not in body


def test_page_link_filtre_les_schemas_et_liens_directs() -> None:
    assert page_link({"page_url": "https://ok.test/f/1"}) == "https://ok.test/f/1"
    assert page_link({"page_url": None, "url": "http://ok.test/page"}) == "http://ok.test/page"
    assert page_link({"page_url": "javascript:alert(1)"}) is None
    assert page_link({"page_url": "magnet:?xt=urn:btih:" + "c" * 40}) is None
    assert page_link({"url": "https://cdn.test/x.torrent"}) is None
    assert page_link({"url": "https://dl-protect.link/x"}) is None
    assert page_link({"url": "ftp://ok.test/f"}) is None
    assert page_link({"page_url": 'https://ok.test/a" onmouseover="x'}) is None
    assert page_link({"page_url": "https://ok.test/a<b>"}) is None


# ---------------------------------------------------------------------------
# Envoi : statut réel de /grab
# ---------------------------------------------------------------------------


def test_grab_added_affiche_le_statut_reel(web: WebFixture) -> None:
    web.grabs["abc"] = GrabResponse(
        status="added", result_id="abc", title="Dune", kind="torrent", target="/downloads/Dune"
    )
    response = web.client.post("/ui/grab", data={"result_id": "abc"})
    assert response.status_code == 200
    assert response.headers.get("x-dlhub-status") == "added"
    assert "Ajouté" in response.text
    assert "/downloads/Dune" in response.text
    assert web.last_grab is not None and web.last_grab.result_id == "abc"


def test_grab_duplicate_affiche_le_statut_reel(web: WebFixture) -> None:
    web.grabs["abc"] = GrabResponse(
        status="duplicate",
        result_id="abc",
        title="Dune",
        kind="torrent",
        target="/downloads/Dune",
        added_at="2026-12-01T10:00:00+00:00",
        message="déjà téléchargé le 2026-12-01T10:00:00+00:00",
    )
    response = web.client.post("/ui/grab", data={"result_id": "abc"})
    assert response.headers.get("x-dlhub-status") == "duplicate"
    assert "Déjà présent" in response.text


def test_grab_erreur_affichee_sans_crash(web: WebFixture) -> None:
    web.grabs["abc"] = HTTPException(status_code=422, detail="lien de téléchargement absent")
    response = web.client.post("/ui/grab", data={"result_id": "abc"})
    assert response.status_code == 200
    assert response.headers.get("x-dlhub-status") == "error"
    assert "lien de téléchargement absent" in response.text


def test_grab_resultat_inconnu_affiche_une_erreur(web: WebFixture) -> None:
    response = web.client.post("/ui/grab", data={"result_id": "inconnu"})
    assert response.status_code == 200
    assert response.headers.get("x-dlhub-status") == "error"
    assert "result_id inconnu" in response.text


# ---------------------------------------------------------------------------
# Historique et sources
# ---------------------------------------------------------------------------


def test_page_historique_lisible(web: WebFixture) -> None:
    web.history.record(
        hash="hash:1", title="Dune", source="prowlarr", kind="torrent",
        target="/downloads/Dune", status="added",
    )
    web.history.record(
        hash="hash:2", title="Film DDL", source="zone_telechargement", kind="ddl",
        target="JDownloader", status="failed",
    )
    body = web.client.get("/ui/history").text
    assert "Dune" in body
    assert "Film DDL" in body
    assert "Ajouté" in body
    assert "Échec" in body


def test_page_sources_lisible(web: WebFixture) -> None:
    web.registry.get("prowlarr").status = "degraded"
    web.registry.get("prowlarr").last_error = "HTTP 403"
    body = web.client.get("/ui/sources").text
    assert "qbit_plugins" in body
    assert "prowlarr" in body
    assert "Dégradé" in body
    assert "HTTP 403" in body


def test_aucun_secret_dans_les_pages(tmp_path: Path) -> None:
    from dataclasses import replace

    settings = replace(
        _settings(tmp_path),
        qbit_url="http://192.0.2.10:8080",
        qbit_user="admin",
        qbit_pass="SECRET_QBIT",
        prowlarr_url="http://192.0.2.11:9696",
        prowlarr_api_key="SECRET_PROWLARR",
    )
    client = TestClient(create_app(settings))
    pages = [
        client.get("/ui").text,
        client.get("/ui/search", params={"q": "dune"}).text,
        client.get("/ui/history").text,
        client.get("/ui/sources").text,
    ]
    for body in pages:
        assert "SECRET_QBIT" not in body
        assert "SECRET_PROWLARR" not in body
        assert "SECRET" not in body


# ---------------------------------------------------------------------------
# Formatage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,attendu",
    [
        (4_200_000_000, "4,20 Go"),
        (700_000_000, "700 Mo"),
        (None, "—"),
        (1536, "1,5 Ko"),
    ],
)
def test_human_size(value: Optional[int], attendu: str) -> None:
    assert human_size(value) == attendu
