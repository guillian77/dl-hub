"""Tests du lot 4 : cohérence de l'empaquetage conteneur.

Ces tests ne construisent pas l'image (aucun démon Docker n'est requis) : ils
vérifient que les quatre descriptions de déploiement (Dockerfile, entrypoint,
template Unraid, docker-compose) restent alignées sur le code.

Le contrat vérifié :

- chaque variable du template et du compose est lue par ``app/config.py``
  (sauf PUID/PGID/UMASK, consommées par l'entrypoint) ;
- la liste des variables est close : retirer une variable du template fait
  échouer le test, en ajouter une sans la documenter aussi ;
- le port 8089 est le même dans le Dockerfile, le template, le compose et le
  défaut de ``Settings`` ;
- le HEALTHCHECK interroge la sonde ``/readyz`` (503 si dégradé) sur le port
  du code, pas ``/health`` qui reste un rapport 200 ;
- le dossier de veille JDownloader et la base sont montés en écriture.
"""

from __future__ import annotations

import ast
import re
import stat
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
TEMPLATE = ROOT / "templates" / "dl-hub.xml"
COMPOSE = ROOT / "docker-compose.yml"
CONFIG_PY = ROOT / "app" / "config.py"

# Variables attendues dans le template ET dans le compose. Cette liste est
# volontairement fermée : c'est elle qui détecte la suppression d'une variable.
EXPECTED_VARIABLES = {
    "PUID",
    "PGID",
    "UMASK",
    "PORT",
    "DLHUB_DB_PATH",
    "QBIT_URL",
    "QBIT_USER",
    "QBIT_PASS",
    "PROWLARR_URL",
    "PROWLARR_API_KEY",
    "JD_WATCH_DIR",
    "MAINTENANCE_TOKEN",
    "PLUGIN_SOURCES",
    "JD_WATCH_STRICT",
}

# Consommées par l'entrypoint (identité du conteneur), pas par Settings.
CONTAINER_ONLY = {"PUID", "PGID", "UMASK"}

PORT = 8089


def _config_env_names() -> set[str]:
    """Toutes les variables lues par app/config.py (``_env``/``_env_list``)."""
    tree = ast.parse(CONFIG_PY.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id not in {"_env", "_env_list"}:
            continue
        for argument in node.args:
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                names.add(argument.value)
    return names


def _template_configs() -> list[dict[str, str]]:
    root = ElementTree.parse(TEMPLATE).getroot()
    assert root.tag == "Container"
    assert root.get("version") == "2"
    configs = []
    for element in root.findall("Config"):
        configs.append(
            {
                "name": element.get("Name", ""),
                "target": element.get("Target", ""),
                "type": element.get("Type", ""),
                "mode": element.get("Mode", ""),
                "mask": element.get("Mask", "false"),
                "default": element.get("Default", ""),
                "text": (element.text or "").strip(),
            }
        )
    return configs


def _compose_environment() -> dict[str, str]:
    """Lecture du bloc ``environment:`` du compose, sans dépendre de PyYAML.

    Le fichier livré est volontairement simple (mapping clé: valeur, deux
    espaces d'indentation par niveau) : un parseur minimal suffit et évite
    d'ajouter une dépendance de test.
    """
    lines = COMPOSE.read_text(encoding="utf-8").splitlines()
    environment: dict[str, str] = {}
    in_block = False
    for line in lines:
        if re.match(r"^\s{4}environment:\s*$", line):
            in_block = True
            continue
        if in_block:
            if not line.strip():
                continue
            match = re.match(r"^\s{6}([A-Z][A-Z0-9_]*):\s*(.*)$", line)
            if match:
                environment[match.group(1)] = match.group(2).strip().strip('"').strip("'")
                continue
            if not line.startswith("      "):
                in_block = False
    return environment


def _compose_list(block: str) -> list[str]:
    lines = COMPOSE.read_text(encoding="utf-8").splitlines()
    items: list[str] = []
    in_block = False
    for line in lines:
        if re.match(rf"^\s{{4}}{block}:\s*$", line):
            in_block = True
            continue
        if in_block:
            match = re.match(r"^\s{6}-\s*(.+?)\s*$", line)
            if match:
                items.append(match.group(1).strip().strip('"').strip("'"))
                continue
            if line.strip() and not line.startswith("      "):
                in_block = False
    return items


def test_template_et_compose_declarent_exactement_les_variables_attendues() -> None:
    template_variables = {
        config["target"] for config in _template_configs() if config["type"] == "Variable"
    }
    compose_variables = set(_compose_environment())

    assert template_variables == EXPECTED_VARIABLES
    assert compose_variables == EXPECTED_VARIABLES


def test_chaque_variable_est_lue_par_la_configuration() -> None:
    known = _config_env_names()
    for variable in EXPECTED_VARIABLES - CONTAINER_ONLY:
        assert variable in known, f"{variable} n'est lue ni par _env ni par _env_list"


def test_masquage_des_secrets_dans_le_template() -> None:
    secrets = {"QBIT_PASS", "PROWLARR_API_KEY", "MAINTENANCE_TOKEN"}
    by_target = {config["target"]: config for config in _template_configs()}
    for name in secrets:
        assert by_target[name]["mask"] == "true", f"{name} doit être masquée"
        assert by_target[name]["default"] == "", f"{name} ne doit pas avoir de valeur par défaut"


def test_port_identique_partout() -> None:
    configs = _template_configs()
    ports = [config for config in configs if config["type"] == "Port"]
    assert [config["target"] for config in ports] == [str(PORT)]
    assert ports[0]["default"] == str(PORT)

    assert re.search(rf"^EXPOSE\s+{PORT}$", DOCKERFILE.read_text(), re.MULTILINE)

    compose_ports = _compose_list("ports")
    assert len(compose_ports) == 1
    host, container = compose_ports[0].rsplit(":", 1)
    assert container == str(PORT)
    assert "8089" in host

    assert _compose_environment()["PORT"] == str(PORT)


def test_port_par_defaut_du_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PORT", raising=False)
    assert Settings.from_env().port == PORT


def test_healthcheck_interroge_la_sonde_de_disponibilite() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    block = re.search(r"^HEALTHCHECK[^\n]*\\\n(?:\s+.*\\\n)*\s+.*$", dockerfile, re.MULTILINE)
    assert block is not None, "aucun HEALTHCHECK dans le Dockerfile"
    instruction = block.group(0)
    # /readyz répond 503 quand une source critique est en erreur : curl -f
    # rend alors le conteneur "unhealthy". /health reste un rapport 200.
    assert "/readyz" in instruction
    assert "/health" not in instruction
    assert str(PORT) in instruction
    assert "--start-period" in instruction
    # curl est installé dans l'image, sinon le healthcheck échoue en boucle.
    assert re.search(r"apt-get install[^\n]*curl", dockerfile)
    # Le compose ne doit pas contredire le healthcheck de l'image.
    compose = COMPOSE.read_text(encoding="utf-8")
    assert "/readyz" in compose
    assert "/health" not in compose


def test_volumes_ecriture_base_et_dossier_de_veille() -> None:
    configs = {config["target"]: config for config in _template_configs() if config["type"] == "Path"}
    assert set(configs) == {"/data", "/watch"}
    for config in configs.values():
        assert config["mode"] == "rw"
        assert config["default"].startswith("/mnt/user/")

    environment = _compose_environment()
    assert environment["DLHUB_DB_PATH"].startswith("/data/")
    assert environment["JD_WATCH_DIR"] == "/watch"

    volumes = _compose_list("volumes")
    assert any(volume.endswith(":/data") for volume in volumes)
    assert any(volume.endswith(":/watch") for volume in volumes)

    # Le template doit donner le même chemin interne que le code.
    by_target = {config["target"]: config for config in _template_configs()}
    assert by_target["JD_WATCH_DIR"]["default"] == "/watch"


def test_template_metadata_et_icone() -> None:
    root = ElementTree.parse(TEMPLATE).getroot()
    assert root.findtext("Name") == "dl-hub"
    assert root.findtext("Repository", "").startswith("ghcr.io/guillian77/dl-hub")
    assert root.findtext("Network") == "bridge"
    assert root.findtext("WebUI", "").endswith(":8089]") or "PORT:8089" in root.findtext("WebUI", "")
    icon = root.findtext("Icon", "")
    assert icon.endswith("templates/dl-hub.png")
    icon_file = ROOT / "templates" / "dl-hub.png"
    assert icon_file.is_file() and icon_file.stat().st_size > 0
    assert icon_file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_entrypoint_executable_et_non_root() -> None:
    assert ENTRYPOINT.is_file()
    mode = ENTRYPOINT.stat().st_mode
    assert mode & stat.S_IXUSR, "docker/entrypoint.sh doit être exécutable"

    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "PUID" in text and "PGID" in text and "UMASK" in text
    assert "umask" in text
    assert "gosu" in text
    assert re.search(r'exec gosu "\$PUID:\$PGID" "\$@"', text)
    # Aucune identité en dur dans le lancement.
    assert "USER " not in DOCKERFILE.read_text(encoding="utf-8")

    # Syntaxe POSIX sh validée par le shell lui-même.
    subprocess.run(["sh", "-n", str(ENTRYPOINT)], check=True)


def test_dockerignore_protege_secrets_et_tests() -> None:
    entries = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    for required in {".git", ".env", "tests", "*.db", "__pycache__"}:
        assert required in entries
