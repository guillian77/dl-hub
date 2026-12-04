"""Cohérence entre le code et la documentation d'API.

`docs/API.md` est la référence lue par les agents ; elle ne doit jamais
diverger de `app/main.py`. Ces tests échouent si :

- une route exposée par le code n'est pas documentée (ajout de route oublié) ;
- une route documentée n'existe plus dans le code (documentation fantôme) ;
- l'authentification de `/maintenance/run` n'est plus décrite.

Aucun import de `app.main` : le module construit l'application (et sa base) au
chargement. Les routes sont lues par analyse statique de l'AST, sans exécuter
le code ni toucher au réseau.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"
DOC = ROOT / "docs" / "API.md"

# Méthodes HTTP reconnues sur l'objet `app` de FastAPI.
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def _routes_from_code(path: Path = MAIN) -> set[tuple[str, str]]:
    """Extrait les couples (MÉTHODE, chemin) des décorateurs ``@app.<methode>``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    routes: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            func = decorator.func
            if not isinstance(func, ast.Attribute) or func.attr not in HTTP_METHODS:
                continue
            if not isinstance(func.value, ast.Name) or func.value.id != "app":
                continue
            if not decorator.args:
                continue
            argument = decorator.args[0]
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                routes.add((func.attr.upper(), argument.value))
    return routes


def _routes_from_headings(text: str) -> set[tuple[str, str]]:
    """Couples (MÉTHODE, chemin) des titres ``## `GET /route` `` (canoniques)."""
    pattern = re.compile(r"^##\s+`(GET|POST|PUT|PATCH|DELETE)\s+(/[^`\s]*)`", re.MULTILINE)
    return {(method, path) for method, path in pattern.findall(text)}


def _routes_from_table(text: str) -> set[tuple[str, str]]:
    """Couples (MÉTHODE, chemin) du tableau, colonnes canonique **et** alias.

    Depuis le passage de l'API sous ``/api``, les alias dépréciés sont
    documentés uniquement dans ce tableau (pas de section dédiée : leur
    contrat est celui de la route canonique, vérifié par
    ``tests/test_api_paths.py``).
    """
    pattern = re.compile(
        r"^\|\s*`(GET|POST|PUT|PATCH|DELETE)\s*`\s*"
        r"\|\s*`(/[^`\s]*)`\s*\|\s*`(/[^`\s]*)`\s*\|",
        re.MULTILINE,
    )
    routes: set[tuple[str, str]] = set()
    for method, canonical, alias in pattern.findall(text):
        routes.add((method, canonical))
        routes.add((method, alias))
    return routes


CODE_ROUTES = _routes_from_code()
DOC_TEXT = DOC.read_text(encoding="utf-8")
DOC_HEADING_ROUTES = _routes_from_headings(DOC_TEXT)
DOC_TABLE_ROUTES = _routes_from_table(DOC_TEXT)
DOC_ROUTES = DOC_HEADING_ROUTES | DOC_TABLE_ROUTES


def test_extraction_du_code_trouve_les_routes_connues() -> None:
    """Garde-fou : une extraction cassée ne doit pas rendre les tests vacues."""
    assert CODE_ROUTES, "aucune route extraite de app/main.py : le parseur est cassé"
    for method, path in (
        ("POST", "/api/search"),
        ("POST", "/api/grab"),
        ("GET", "/api/history"),
        ("GET", "/api/sources"),
        ("GET", "/api/health"),
        ("GET", "/api/readyz"),
        ("POST", "/api/maintenance/run"),
    ):
        assert (method, path) in CODE_ROUTES
    # Les alias dépréciés doivent rester exposés par le code.
    for method, path in (
        ("POST", "/search"),
        ("POST", "/grab"),
        ("GET", "/history"),
        ("GET", "/sources"),
        ("GET", "/health"),
        ("GET", "/readyz"),
        ("POST", "/maintenance/run"),
    ):
        assert (method, path) in CODE_ROUTES


def test_toutes_les_routes_du_code_sont_documentees() -> None:
    """Échoue dès qu'une route de `app/main.py` manque dans `docs/API.md`."""
    manquantes = sorted(CODE_ROUTES - DOC_ROUTES)
    assert not manquantes, (
        "route(s) exposée(s) par app/main.py mais absente(s) de docs/API.md : "
        + ", ".join(f"{method} {path}" for method, path in manquantes)
    )


def test_aucune_route_documentee_n_est_fantome() -> None:
    """Une route documentée qui n'existe plus induit un agent en erreur."""
    fantomes = sorted(DOC_ROUTES - CODE_ROUTES)
    assert not fantomes, (
        "route(s) documentée(s) dans docs/API.md mais absente(s) de app/main.py : "
        + ", ".join(f"{method} {path}" for method, path in fantomes)
    )


def test_les_deux_ensembles_sont_identiques() -> None:
    """Le contrat est exactement l'ensemble des routes exposées."""
    assert CODE_ROUTES == DOC_ROUTES


def test_maintenance_run_documente_l_authentification_bearer() -> None:
    """`/maintenance/run` exige un jeton : la doc doit le dire explicitement."""
    assert "MAINTENANCE_TOKEN" in DOC_TEXT
    assert "Authorization: Bearer" in DOC_TEXT
    assert re.search(r"`401`", DOC_TEXT)
    assert re.search(r"`404`", DOC_TEXT)


@pytest.mark.parametrize("method,path", sorted(DOC_HEADING_ROUTES))
def test_chaque_route_canonique_a_un_exemple_de_reponse(method: str, path: str) -> None:
    """Chaque section de route canonique contient un bloc JSON d'exemple."""
    heading = f"## `{method} {path}`"
    start = DOC_TEXT.find(heading)
    assert start != -1, f"section absente pour {method} {path}"
    suivant = DOC_TEXT.find("\n## ", start + len(heading))
    section = DOC_TEXT[start : suivant if suivant != -1 else len(DOC_TEXT)]
    assert "```json" in section, f"aucun exemple JSON pour {method} {path}"


def test_chaque_route_canonique_a_une_section_et_pas_un_alias() -> None:
    """Les sections décrivent uniquement les routes canoniques sous /api."""
    assert DOC_HEADING_ROUTES, "aucune section de route extraite de docs/API.md"
    hors_api = {route for route in DOC_HEADING_ROUTES if not route[1].startswith("/api/")}
    assert not hors_api, f"section(s) dédiée(s) à un alias : {sorted(hors_api)}"


def test_les_alias_sont_documentes_dans_le_tableau() -> None:
    """Chaque alias du code figure dans le tableau, marqué déprécié."""
    alias = {route for route in CODE_ROUTES if not route[1].startswith("/api/")}
    assert alias, "aucun alias détecté : le test ne protège plus la transition"
    manquants = sorted(alias - DOC_TABLE_ROUTES)
    assert not manquants, (
        "alias exposé(s) par app/main.py mais absent(s) du tableau de docs/API.md : "
        + ", ".join(f"{method} {path}" for method, path in manquants)
    )
    assert "Alias déprécié" in DOC_TEXT
    assert "deprecated" in DOC_TEXT
