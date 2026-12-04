"""Équivalence stricte entre les routes canoniques ``/api`` et leurs alias.

L'API JSON a été déplacée sous ``/api`` (issue #49) sans rupture : chaque
ancien chemin reste servi par la même fonction, avec le même code HTTP, le
même ``Content-Type`` et le même corps JSON. Ces tests échouent si un alias
disparaît ou diverge de sa route canonique.

Les scénarios choisis sont déterministes (aucune source réseau configurée,
aucune horloge dans le corps) pour que la comparaison octet à octet soit
légitime.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

# (méthode, route canonique, alias) : le contrat public de la transition.
ROUTES: list[tuple[str, str, str]] = [
    ("GET", "/api/health", "/health"),
    ("GET", "/api/readyz", "/readyz"),
    ("GET", "/api/sources", "/sources"),
    ("GET", "/api/history", "/history"),
    ("POST", "/api/search", "/search"),
    ("POST", "/api/grab", "/grab"),
    ("POST", "/api/maintenance/run", "/maintenance/run"),
]

AUTH = {"Authorization": "Bearer jeton-de-test"}


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "qbit_url": "",
        "qbit_user": "",
        "qbit_pass": "",
        "prowlarr_url": "",
        "prowlarr_api_key": "",
        "db_path": str(tmp_path / "dlhub.sqlite3"),
        "port": 8089,
        "savepath": "/downloads/torrents",
        "category": "dl-hub",
        "http_timeout": 2.0,
        "search_timeout": 2.0,
        "grab_timeout": 0.5,
        "jd_watch_dir": "",
        "ddl_enabled": False,
        "cpasbien_enabled": False,
        "oxtorrent_enabled": False,
        "maintenance_enabled": False,
        "maintenance_token": "jeton-de-test",
    }
    values.update(overrides)
    return Settings(**values)


def make_app(tmp_path: Path, **overrides: Any) -> Any:
    return create_app(make_settings(tmp_path, **overrides))


def make_client(tmp_path: Path, **overrides: Any) -> TestClient:
    return TestClient(make_app(tmp_path, **overrides))


def assert_meme_reponse(
    client: TestClient,
    method: str,
    canonical: str,
    alias: str,
    **kwargs: Any,
) -> None:
    """Appelle les deux chemins et exige code, Content-Type et corps identiques."""
    reference = client.request(method, canonical, **kwargs)
    ancien = client.request(method, alias, **kwargs)

    assert ancien.status_code == reference.status_code, (
        f"{method} {alias} renvoie {ancien.status_code}, "
        f"{method} {canonical} renvoie {reference.status_code}"
    )
    assert ancien.headers.get("content-type") == reference.headers.get("content-type")
    assert ancien.json() == reference.json(), (
        f"corps JSON différent entre {canonical} et {alias}"
    )
    # Même fonction : la sérialisation doit être identique, pas seulement équivalente.
    assert ancien.content == reference.content


# ---------------------------------------------------------------------------
# Couples route canonique / alias, sur des scénarios représentatifs.
# ---------------------------------------------------------------------------


def test_health_alias_identique(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(client, "GET", "/api/health", "/health")


def test_readyz_alias_identique(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(client, "GET", "/api/readyz", "/readyz")


def test_sources_alias_identique(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(client, "GET", "/api/sources", "/sources")


def test_history_alias_identique(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(
            client, "GET", "/api/history?limit=5", "/history?limit=5"
        )


def test_search_alias_identique_succes(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(
            client,
            "POST",
            "/api/search",
            "/search",
            json={"query": "andor", "min_seeders": 10},
        )


def test_search_alias_identique_validation_422(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(client, "POST", "/api/search", "/search", json={})


def test_grab_alias_identique_requete_invalide(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(client, "POST", "/api/grab", "/grab", json={})


def test_grab_alias_identique_resultat_inconnu(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        assert_meme_reponse(
            client,
            "POST",
            "/api/grab",
            "/grab",
            json={"result_id": "inconnu"},
        )


def test_maintenance_run_401_sans_jeton_sur_les_deux_chemins(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        canonical = client.post("/api/maintenance/run?job=liveness")
        alias = client.post("/maintenance/run?job=liveness")

        assert canonical.status_code == 401
        assert alias.status_code == 401
        assert alias.headers.get("www-authenticate") == "Bearer"
        assert canonical.headers.get("www-authenticate") == "Bearer"
        assert alias.content == canonical.content


def test_maintenance_run_alias_identique_avec_jeton(tmp_path: Path) -> None:
    # MAINTENANCE_ENABLED=0 : le jeton passe, la route répond 503 (déterministe).
    with make_client(tmp_path) as client:
        assert_meme_reponse(
            client,
            "POST",
            "/api/maintenance/run?job=liveness",
            "/maintenance/run?job=liveness",
            headers=AUTH,
        )


# ---------------------------------------------------------------------------
# Inventaire et OpenAPI : un alias manquant doit faire échouer la suite.
# ---------------------------------------------------------------------------


def test_toutes_les_paires_sont_exposees(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    schema = app.openapi()
    for method, canonical, alias in ROUTES:
        assert canonical in schema["paths"], f"route canonique absente : {canonical}"
        assert alias in schema["paths"], f"alias absent : {alias}"
        operation = schema["paths"][canonical]
        assert method.lower() in operation, f"{method} absent de {canonical}"
        assert method.lower() in schema["paths"][alias], f"{method} absent de {alias}"


def test_openapi_marque_les_alias_deprecies(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    schema = app.openapi()
    for method, canonical, alias in ROUTES:
        methode = method.lower()
        canonique = schema["paths"][canonical][methode]
        ancienne = schema["paths"][alias][methode]
        assert canonique.get("deprecated", False) is False, (
            f"{method} {canonical} ne doit pas être déprécié"
        )
        assert ancienne.get("deprecated") is True, (
            f"{method} {alias} doit être marqué déprécié dans l'OpenAPI"
        )


@pytest.mark.parametrize("method,canonical,alias", ROUTES)
def test_alias_repond_comme_la_route_canonique(
    tmp_path: Path, method: str, canonical: str, alias: str
) -> None:
    """Filet générique : chaque alias existe (sinon 404 ≠ code canonique)."""
    client = make_client(tmp_path)
    scenarios: dict[str, dict[str, Any]] = {
        "/api/search": {"json": {"query": "andor"}},
        "/api/grab": {"json": {"result_id": "inconnu"}},
    }
    assert_meme_reponse(client, method, canonical, alias, **scenarios.get(canonical, {}))
