"""Comportement des sondes : /health (compatibilité) et /readyz (#26, #28).

``/health`` reste un rapport 200 lisible par les clients existants ; ``/readyz``
est la sonde du HEALTHCHECK et passe en 503 quand une source configurée est en
erreur ou quand le dossier de veille JDownloader n'est pas un vrai point de
montage (les .crawljob seraient écrits dans la couche éphémère).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.health import is_mount_point, watch_dir_problem
from app.main import create_app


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
        "cpasbien_enabled": False,
        "oxtorrent_enabled": False,
        "maintenance_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)


def make_client(tmp_path: Path, **overrides: Any) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path, **overrides)))


def test_is_mount_point_distingue_racine_et_dossier_ordinaire(tmp_path: Path) -> None:
    assert is_mount_point("/") is True
    assert is_mount_point(str(tmp_path)) is False
    assert is_mount_point("") is False


def test_watch_dir_problem_absent_non_monte_puis_rien(tmp_path: Path) -> None:
    absent = tmp_path / "absent"
    assert watch_dir_problem(str(absent)) is not None
    assert "absent" in (watch_dir_problem(str(absent)) or "")

    present = tmp_path / "present"
    present.mkdir()
    problem = watch_dir_problem(str(present))
    assert problem is not None and "non monté" in problem

    assert watch_dir_problem("") is None


def test_readyz_200_quand_rien_n_est_configure(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    with client:
        assert client.get("/health").status_code == 200
        ready = client.get("/readyz")
    assert ready.status_code == 200, ready.text
    assert ready.json()["status"] == "ready"
    assert ready.json()["problems"] == []


def test_readyz_503_quand_une_source_configurée_est_en_erreur(tmp_path: Path) -> None:
    # qbit configuré mais injoignable : l'état est forcé, aucun réseau requis.
    client = make_client(
        tmp_path,
        qbit_url="http://127.0.0.1:1",
        qbit_user="admin",
        qbit_pass="secret-de-test",
    )
    with client:
        state = client.app.state.registry.get("qbit_plugins")
        assert state.configured is True
        state.status = "error"
        state.last_error = "injoignable"

        health = client.get("/health")
        ready = client.get("/readyz")

    # Compatibilité : /health continue de répondre 200 et de décrire l'état.
    assert health.status_code == 200
    assert health.json()["status"] == "degraded"
    # La sonde Docker, elle, doit échouer.
    assert ready.status_code == 503, ready.text
    assert ready.json()["status"] == "not-ready"
    assert any("qbit_plugins" in problem for problem in ready.json()["problems"])


def test_readyz_503_pour_une_source_degradee(tmp_path: Path) -> None:
    client = make_client(
        tmp_path,
        prowlarr_url="http://127.0.0.1:1",
        prowlarr_api_key="cle-de-test",
    )
    with client:
        client.app.state.registry.get("prowlarr").status = "degraded"
        ready = client.get("/readyz")
    assert ready.status_code == 503, ready.text
    assert any("prowlarr" in problem for problem in ready.json()["problems"])


def test_readyz_503_quand_le_dossier_de_veille_n_est_pas_monte(tmp_path: Path) -> None:
    # tmp_path existe mais n'est pas un point de montage : exactement le cas
    # d'un /watch oublié au `docker run`, qui écrirait dans la couche éphémère.
    watch = tmp_path / "watch"
    watch.mkdir()
    client = make_client(tmp_path, jd_watch_dir=str(watch), ddl_enabled=True)
    with client:
        ready = client.get("/readyz")
    assert ready.status_code == 503, ready.text
    assert any("non monté" in problem for problem in ready.json()["problems"])


def test_readyz_ne_bloque_pas_si_le_ddl_est_desactive(tmp_path: Path) -> None:
    watch = tmp_path / "watch"
    watch.mkdir()
    client = make_client(tmp_path, jd_watch_dir=str(watch), ddl_enabled=False)
    with client:
        ready = client.get("/readyz")
    assert ready.status_code == 200, ready.text


