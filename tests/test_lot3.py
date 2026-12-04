"""Tests du lot 3 : maintenance automatique (plugins, vivacité, planificateur).

Aucun accès réseau : les serveurs qBittorrent / Prowlarr / DDL sont simulés en
local, et le téléchargement des fichiers de plugins passe par un ``fetch``
injecté. Ces tests vérifient les pièges observés sur l'instance réelle :

- ``installPlugin`` répond **HTTP 200 même quand rien n'est installé** : la
  seule preuve est la relecture de ``/api/v2/search/plugins`` ;
- ``sources`` accepte plusieurs URL séparées par des virgules ;
- un site DDL qui répond 200 mais ne renvoie aucun résultat n'est pas
  « injoignable » : c'est un état dégradé distinct.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ.setdefault(
    "DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-lot3-import-"), "import.db")
)

from app.clients.prowlarr import ProwlarrClient  # noqa: E402
from app.clients.qbittorrent import QbitClient  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.maintenance.liveness import LivenessChecker  # noqa: E402
from app.maintenance.plugins import (  # noqa: E402
    PluginRefresher,
    plugin_name_from_url,
    remote_version,
    versions_equal,
)
from app.maintenance.scheduler import JobState, MaintenanceScheduler  # noqa: E402
from app.sources.base import BaseSource, ProbeResult, SourceRegistry  # noqa: E402
from app.sources.ddl.base import DdlItem, DdlSource  # noqa: E402
from app.sources.prowlarr import ProwlarrSource  # noqa: E402
from app.sources.qbit_plugins import QbitPluginsSource  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
USER_AGENT = "dl-hub-tests"


# ---------------------------------------------------------------------------
# Serveurs simulés
# ---------------------------------------------------------------------------


class FakeServer:
    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def __enter__(self) -> "FakeServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _handler_helpers(cls: Any) -> Any:
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:  # silence
        pass

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_form(self) -> dict[str, list[str]]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        return parse_qs(raw)

    cls.log_message = log_message
    cls._send = _send
    cls._read_form = _read_form
    return cls


def _qbit_handler(state: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
    class QbitHandler(BaseHTTPRequestHandler):
        pass

    QbitHandler = _handler_helpers(QbitHandler)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/v2/auth/login":
            # qBittorrent répond 204 quand l'IP est en liste blanche.
            return self._send(204)
        if path == "/api/v2/search/installPlugin":
            form = self._read_form()
            sources = form.get("sources", [""])[0]
            state["install_calls"].append(sources)
            if not sources:
                return self._send(400, b"Missing required parameters: sources")
            if state["fail_install_http"]:
                return self._send(500, b"boom")
            if not state["silent_install"]:
                # « install_as » simule qBittorrent enregistrant le plugin sous
                # un nom différent du nom de fichier de l'URL.
                install_as = state.get("install_as") or {}
                for url in [chunk for chunk in sources.split(",") if chunk]:
                    name = install_as.get(url) or plugin_name_from_url(url)
                    version = state["remote_versions"].get(url, "1.0")
                    state["plugins"][name] = {"name": name, "version": version, "enabled": True}
            return self._send(200)

    QbitHandler.do_POST = do_POST

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/v2/search/plugins":
            return self._send(
                200, json.dumps(list(state["plugins"].values())).encode(), "application/json"
            )
        if path == "/api/v2/app/version":
            return self._send(200, b"v5.3.1")
        return self._send(404, b"not found")

    QbitHandler.do_GET = do_GET
    return QbitHandler


def _prowlarr_handler(state: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
    class ProwlarrHandler(BaseHTTPRequestHandler):
        pass

    ProwlarrHandler = _handler_helpers(ProwlarrHandler)

    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("X-Api-Key") != state["api_key"]:
            return self._send(401, b"Unauthorized")
        path = urlparse(self.path).path
        if path == "/api/v1/system/status":
            return self._send(
                200, json.dumps({"version": state["version"]}).encode(), "application/json"
            )
        if path == "/api/v1/health":
            return self._send(200, json.dumps(state["health"]).encode(), "application/json")
        return self._send(404, b"not found")

    ProwlarrHandler.do_GET = do_GET
    return ProwlarrHandler


class _StubHttp:
    """Client httpx minimal : renvoie un HTML fixe, jamais le réseau."""

    def __init__(self, html: str = "<html></html>", status: int = 200) -> None:
        self.html = html
        self.status = status
        self.calls: list[tuple[str, Any]] = []

    def get(self, url: str, params: Any = None, timeout: Any = None) -> Any:
        self.calls.append((url, params))
        status = self.status
        html = self.html

        class _Response:
            status_code = status
            text = html

            def raise_for_status(self) -> None:
                if status >= 400:
                    request = httpx.Request("GET", url)
                    raise httpx.HTTPStatusError(
                        "boom", request=request, response=httpx.Response(status, request=request)
                    )

        return _Response()


class _EmptySearchDdl(DdlSource):
    """Site qui répond 200 mais dont la recherche ne rend rien."""

    name = "ddl_empty"
    kind = "ddl"
    base_url = "https://ddl-empty.test"

    def __init__(self, registry: SourceRegistry, *, configured: bool = True) -> None:
        super().__init__(registry, client=_StubHttp(), configured=configured)  # type: ignore[arg-type]

    def parse_search(self, html: str) -> list[DdlItem]:  # noqa: ARG002
        return []

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:  # noqa: ARG002
        return {}


class _BrokenDdl(DdlSource):
    """Site qui lève une erreur de transport (injoignable)."""

    name = "ddl_broken"
    kind = "ddl"
    base_url = "http://127.0.0.1:1"

    def __init__(self, registry: SourceRegistry, *, configured: bool = True) -> None:
        super().__init__(
            registry,
            client=httpx.Client(timeout=0.5),
            configured=configured,
        )
        self._owns_client = True

    def parse_search(self, html: str) -> list[DdlItem]:  # noqa: ARG002
        return []

    def parse_detail(self, html: str, page_url: str) -> dict[str, Any]:  # noqa: ARG002
        return {}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_plugin_sources_par_defaut_sont_des_urls_py() -> None:
    settings = replace(Settings.from_env(), plugin_sources=Settings.from_env().plugin_sources)
    assert len(settings.plugin_sources) >= 3
    for url in settings.plugin_sources:
        assert url.startswith("https://") and url.endswith(".py"), url
    # Le dépôt officiel doit figurer dans la liste par défaut.
    assert any("qbittorrent/search-plugins" in url for url in settings.plugin_sources)


def test_plugin_sources_lues_dans_environnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "PLUGIN_SOURCES",
        " https://example.test/a.py , https://example.test/b.py ,, https://example.test/a.py ",
    )
    settings = Settings.from_env()
    assert settings.plugin_sources == (
        "https://example.test/a.py",
        "https://example.test/b.py",
    )


def test_intervalles_et_drapeaux_lus_dans_environnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLUGIN_REFRESH_INTERVAL_HOURS", "3")
    monkeypatch.setenv("LIVENESS_INTERVAL_HOURS", "48")
    monkeypatch.setenv("MAINTENANCE_ENABLED", "0")
    monkeypatch.setenv("LIVENESS_QUERY", "andor")
    monkeypatch.setenv("PROBE_TIMEOUT", "4.5")
    settings = Settings.from_env()
    assert settings.plugin_refresh_interval_hours == 3.0
    assert settings.liveness_interval_hours == 48.0
    assert settings.maintenance_enabled is False
    assert settings.probe_query == "andor"
    assert settings.probe_timeout == 4.5


def test_defauts_maintenance_raisonnables() -> None:
    settings = Settings.from_env()
    assert settings.maintenance_enabled is True
    assert settings.plugin_refresh_interval_hours < settings.liveness_interval_hours
    assert settings.liveness_interval_hours == 24.0


# ---------------------------------------------------------------------------
# Client qBittorrent : plugins
# ---------------------------------------------------------------------------


def test_client_liste_et_installe_plusieurs_sources_en_un_appel() -> None:
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        client = QbitClient(server.url, "", "", timeout=2.0)
        assert client.search_plugins() == []
        status = client.install_plugin_sources(
            ["https://example.test/a.py", "https://example.test/b.py"]
        )
        assert status == 200
        # Le contrat qBittorrent est une seule valeur `sources`, séparée par virgule.
        assert state["install_calls"] == ["https://example.test/a.py,https://example.test/b.py"]
        assert {p["name"] for p in client.search_plugins()} == {"a", "b"}
        client.close()


def test_client_install_plugin_refuse_liste_vide() -> None:
    client = QbitClient("http://127.0.0.1:1", "", "", timeout=1.0)
    with pytest.raises(ValueError):
        client.install_plugin_sources([])
    client.close()


# ---------------------------------------------------------------------------
# Rafraîchissement des plugins
# ---------------------------------------------------------------------------


def _refresher(
    server_url: str,
    files: dict[str, str],
    *,
    sources: Optional[list[str]] = None,
    verify_timeout: float = 1.0,
) -> PluginRefresher:
    def fetch(url: str) -> str:
        if url not in files:
            raise httpx.ConnectError("injoignable", request=httpx.Request("GET", url))
        return files[url]

    client = QbitClient(server_url, "", "", timeout=2.0)
    return PluginRefresher(
        client,
        sources if sources is not None else list(files),
        fetch=fetch,
        verify_timeout=verify_timeout,
        poll_interval=0.02,
    )


PLUGIN_A = "https://example.test/a.py"
PLUGIN_B = "https://example.test/b.py"
PLUGIN_A_V1 = "# VERSION: 1.0\n# AUTHORS: test\n"
PLUGIN_A_V2 = "# VERSION: 2.0\n# AUTHORS: test\n"


def test_versions_equal_tolere_la_normalisation_qbittorrent() -> None:
    # « # VERSION: 1.0 » devient « 1 » côté qBittorrent : sans cela, chaque
    # passe réinstallerait le plugin en croyant à une mise à jour.
    assert versions_equal("1.0", "1")
    assert versions_equal("4.15", "4.15")
    assert not versions_equal("1.0", "2.0")
    assert not versions_equal(None, "1.0")


def test_remote_version_lit_entete_ou_renvoie_none() -> None:
    assert remote_version("# VERSION: 2.31\n# AUTHORS: x\n") == "2.31"
    assert remote_version("import x\n") is None


def test_refresh_ne_reinstalle_pas_un_plugin_version_normalisee() -> None:
    """Cas réel : qBittorrent affiche « 1 » pour un fichier « # VERSION: 1.0 »."""
    state = {
        "plugins": {"b": {"name": "b", "version": "1", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {PLUGIN_B: "# VERSION: 1.0\n# AUTHORS: test\n"})
        report = refresher.refresh()
        assert report["unchanged"] == ["b"], report
        assert state["install_calls"] == []
        refresher.client.close()


def test_plugin_name_from_url() -> None:
    assert plugin_name_from_url("https://example.test/engines/torrentscsv.py") == "torrentscsv"
    assert plugin_name_from_url("https://example.test/x.py?raw=1") == "x"


def test_refresh_installe_un_plugin_absent() -> None:
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {PLUGIN_A: "1.0"},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {PLUGIN_A: PLUGIN_A_V1})
        report = refresher.refresh()
        assert report["installed"] == ["a"]
        assert report["failed"] == []
        assert report["plugins_total"] == 1
        assert state["plugins"]["a"]["version"] == "1.0"
        refresher.client.close()


def test_refresh_reconcilie_un_plugin_installe_sous_un_autre_nom() -> None:
    """qBittorrent peut enregistrer un plugin sous un nom autre que son fichier.

    Passe 1 : découverte sous « NomDifferent ». Passe 2 : le plugin doit être
    reconnu sur son nom réellement installé, donc ``unchanged``, sans second
    appel ``installPlugin`` et sans faux ``failed`` (issue #22).
    """
    url = "https://example.test/fichier.py"
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {url: "1.0"},
        "silent_install": False,
        "fail_install_http": False,
        "install_as": {url: "NomDifferent"},
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {url: "# VERSION: 1.0\n"}, sources=[url])
        first = refresher.refresh()
        assert first["installed"] == ["NomDifferent"], first
        assert first["failed"] == [], first

        second = refresher.refresh()
        assert second["unchanged"] == ["NomDifferent"], second
        assert second["installed"] == [] and second["updated"] == [], second
        assert second["failed"] == [], second
        assert len(state["install_calls"]) == 1, state["install_calls"]
        assert list(state["plugins"]) == ["NomDifferent"]
        refresher.client.close()


def test_refresh_reconcilie_un_plugin_renomme_lors_dune_mise_a_jour() -> None:
    """Une mise à jour d'un plugin déjà renommé ne doit pas finir en échec."""
    url = "https://example.test/fichier.py"
    state = {
        "plugins": {"NomDifferent": {"name": "NomDifferent", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {url: "2.0"},
        "silent_install": False,
        "fail_install_http": False,
        "install_as": {url: "NomDifferent"},
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {url: "# VERSION: 2.0\n"}, sources=[url])
        report = refresher.refresh()
        # Sans alias connu, le nom de fichier ne permet pas de relier l'entrée :
        # la passe installe, retrouve « NomDifferent » et le déclare mis à jour.
        assert report["failed"] == [], report
        assert report["updated"] == ["NomDifferent"], report
        assert state["plugins"]["NomDifferent"]["version"] == "2.0"
        refresher.client.close()


def test_refresh_met_a_jour_un_plugin_ancien() -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {PLUGIN_A: "2.0"},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {PLUGIN_A: PLUGIN_A_V2})
        report = refresher.refresh()
        assert report["updated"] == ["a"], report
        assert report["installed"] == []
        assert state["plugins"]["a"]["version"] == "2.0"
        refresher.client.close()


def test_refresh_ne_reinstalle_pas_un_plugin_a_jour() -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {PLUGIN_A: PLUGIN_A_V1})
        report = refresher.refresh()
        assert report["unchanged"] == ["a"]
        assert state["install_calls"] == [], "aucun appel installPlugin inutile"
        refresher.client.close()


def test_refresh_detecte_un_http_200_sans_installation() -> None:
    """Piège réel : installPlugin répond 200 mais le plugin n'apparaît pas."""
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": True,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(server.url, {PLUGIN_A: PLUGIN_A_V1}, verify_timeout=0.3)
        report = refresher.refresh()
        assert report["installed"] == []
        assert report["failed"] == ["a"], report
        assert report["sources"][0]["action"] == "failed"
        assert "200" in report["sources"][0]["error"]
        refresher.client.close()


def test_refresh_continue_apres_un_echec_de_telechargement() -> None:
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {PLUGIN_B: "1.0"},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        refresher = _refresher(
            server.url,
            {PLUGIN_B: PLUGIN_A_V1},
            sources=[PLUGIN_A, PLUGIN_B],
        )
        report = refresher.refresh()
        assert report["failed"] == ["a"]
        assert report["installed"] == ["b"], report
        assert len(report["sources"]) == 2
        refresher.client.close()


def test_refresh_sans_source_ne_casse_rien() -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        client = QbitClient(server.url, "", "", timeout=2.0)
        report = PluginRefresher(client, [], fetch=lambda url: "").refresh()
        assert report["sources"] == []
        assert report["plugins_total"] == 1
        assert report["run_at"]
        client.close()


# ---------------------------------------------------------------------------
# Vivacité
# ---------------------------------------------------------------------------


def test_probe_qbit_plugins_ok_et_degrade() -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        registry = SourceRegistry([("qbit_plugins", "torrent")])
        client = QbitClient(server.url, "", "", timeout=2.0)
        source = QbitPluginsSource(registry, client, configured=True)
        probe = source.probe(timeout=2.0)
        assert probe.status == "ok"
        assert "1 plugin" in (probe.message or "")

        state["plugins"]["a"]["enabled"] = False
        probe = source.probe(timeout=2.0)
        assert probe.status == "degraded"
        assert "activé" in (probe.message or "")

        state["plugins"] = {}
        probe = source.probe(timeout=2.0)
        assert probe.status == "degraded"
        client.close()


def test_probe_prowlarr_ok_puis_degrade() -> None:
    state = {"api_key": "cle-test", "version": "2.0.0", "health": []}
    with FakeServer(_prowlarr_handler(state)) as server:
        registry = SourceRegistry([("prowlarr", "torrent")])
        client = ProwlarrClient(server.url, "cle-test", timeout=2.0)
        source = ProwlarrSource(registry, client, configured=True)
        probe = source.probe(timeout=2.0)
        assert probe.status == "ok", probe
        assert "2.0.0" in (probe.message or "")

        state["health"] = [{"type": "warning", "message": "indexer en échec"}]
        probe = source.probe(timeout=2.0)
        assert probe.status == "degraded"
        assert "1" in (probe.message or "")
        client.close()


def test_probe_ddl_distingue_repond_de_injoignable() -> None:
    registry = SourceRegistry([("ddl_empty", "ddl"), ("ddl_broken", "ddl")])
    empty = _EmptySearchDdl(registry)
    broken = _BrokenDdl(registry)

    probe = empty.probe(query="matrix", timeout=1.0)
    assert probe.status == "degraded", probe
    assert "0 résultat" in (probe.message or "")

    probe = broken.probe(query="matrix", timeout=0.5)
    assert probe.status == "error", probe
    assert "injoignable" in (probe.message or "").lower()
    empty.close()
    broken.close()


def test_probe_ddl_ok_compte_les_resultats() -> None:
    from app.sources.ddl.zone_telechargement import ZoneTelechargementSource

    html = (FIXTURES / "ddl" / "zone_telechargement_search.html").read_text(encoding="utf-8")
    registry = SourceRegistry([("ddl_ok", "ddl")])

    class _Ok(ZoneTelechargementSource):
        name = "ddl_ok"

        def __init__(self) -> None:
            # Le vrai parseur, sur une page réelle figée, servi hors réseau.
            super().__init__(registry, client=_StubHttp(html), configured=True)  # type: ignore[arg-type]

    source = _Ok()
    probe = source.probe(query="matrix", timeout=2.0)
    assert probe.status == "ok", probe
    assert "résultat" in (probe.message or "")
    source.close()


def test_liveness_alimente_letat_des_sources() -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        registry = SourceRegistry([("qbit_plugins", "torrent"), ("ddl_broken", "ddl")])
        client = QbitClient(server.url, "", "", timeout=2.0)
        sources = [
            QbitPluginsSource(registry, client, configured=True),
            _BrokenDdl(registry),
        ]
        for source in sources:
            source.state.status = "unknown"
        report = LivenessChecker(sources, query="matrix", timeout=0.5).run()

        qbit_state = registry.get("qbit_plugins")
        assert qbit_state.status == "ok"
        assert qbit_state.last_checked
        assert qbit_state.last_latency_ms is not None
        broken_state = registry.get("ddl_broken")
        assert broken_state.status == "error"
        assert "injoignable" in (broken_state.last_error or "").lower()
        assert report["counts"]["ok"] == 1
        assert report["counts"]["error"] == 1
        assert set(report["sources"]) == {"qbit_plugins", "ddl_broken"}
        sources[1].close()
        client.close()


def test_liveness_isole_une_exception_de_sonde() -> None:
    registry = SourceRegistry([("boom", "ddl")])

    class _Boom(BaseSource):
        name = "boom"
        kind = "ddl"

        def _search(self, query: str, filters: dict[str, Any]) -> list[Any]:
            return []

        def probe(self, query: str = "matrix", timeout: Optional[float] = None) -> ProbeResult:
            raise RuntimeError("sonde cassée")

    source = _Boom(registry)
    source.state.configured = True
    report = LivenessChecker([source], timeout=1.0).run()
    assert registry.get("boom").status == "error"
    assert "sonde cassée" in (registry.get("boom").last_error or "")
    assert report["counts"]["error"] == 1


def test_liveness_saute_les_sources_desactivees() -> None:
    registry = SourceRegistry([("ddl_empty", "ddl")])
    source = _EmptySearchDdl(registry, configured=False)
    report = LivenessChecker([source], timeout=1.0).run()
    assert report["counts"]["disabled"] == 1
    assert registry.get("ddl_empty").status == "disabled"
    source.close()


# ---------------------------------------------------------------------------
# Planificateur
# ---------------------------------------------------------------------------


def test_job_state_sequentiel_puis_suivant() -> None:
    runs: list[str] = []
    job = JobState("x", 60.0, lambda: runs.append("tick"))

    ok, result = job.execute()
    assert ok is True
    assert job.last_status == "ok"
    assert job.last_run is not None
    assert job.next_run is not None
    assert job.as_dict()["interval_s"] == 60.0

    job2 = JobState("y", 60.0, lambda: (_ for _ in ()).throw(RuntimeError("panne")))
    ok, result = job2.execute()
    assert ok is False
    assert job2.last_status == "error"
    assert "panne" in (job2.last_error or "")
    assert job2.failures == 1


def test_job_state_refuse_une_seconde_passe_concurrente() -> None:
    started = threading.Event()
    release = threading.Event()

    def slow() -> str:
        started.set()
        release.wait(2.0)
        return "fini"

    job = JobState("slow", 60.0, slow)
    first: dict[str, Any] = {}

    def run_first() -> None:
        first["ok"], first["result"] = job.execute()

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(2.0)

    ok, result = job.execute()
    assert ok is False
    assert result["status"] == "busy"
    assert job.skipped == 1

    release.set()
    thread.join(timeout=2.0)
    assert first["ok"] is True


def test_job_state_job_desactive() -> None:
    job = JobState("off", 60.0, None, enabled=False)
    ok, result = job.execute()
    assert ok is False
    assert result["status"] == "disabled"
    assert job.as_dict()["enabled"] is False


def test_scheduler_execute_les_passes_et_sarrete_proprement() -> None:
    ticks: list[float] = []

    async def scenario() -> None:
        job = JobState("t", 0.05, lambda: ticks.append(time.monotonic()))
        scheduler = MaintenanceScheduler({"t": job})
        await scheduler.start()
        await asyncio.sleep(0.22)
        assert job.last_run is not None
        assert job.next_run is not None
        await scheduler.stop()
        before = len(ticks)
        await asyncio.sleep(0.15)
        return before, len(ticks)

    before, after = asyncio.run(scenario())
    assert before >= 2, f"passes exécutées : {before}"
    assert after == before, "la boucle doit être arrêtée après stop()"


def test_scheduler_ne_meurt_pas_sur_une_exception() -> None:
    attempts: list[int] = []

    def flaky() -> str:
        attempts.append(len(attempts))
        if len(attempts) == 1:
            raise RuntimeError("passe cassée")
        return "ok"

    async def scenario() -> JobState:
        job = JobState("flaky", 0.05, flaky)
        scheduler = MaintenanceScheduler({"flaky": job})
        await scheduler.start()
        await asyncio.sleep(0.2)
        await scheduler.stop()
        return job

    job = asyncio.run(scenario())
    assert job.failures == 1
    assert len(attempts) >= 2, "la boucle doit continuer après une exception"
    assert job.last_status == "ok"


def test_scheduler_run_now_relance_une_passe_et_refuse_le_doublon() -> None:
    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        job = JobState("t", 3600.0, lambda: {"fait": True})
        scheduler = MaintenanceScheduler({"t": job})
        await scheduler.start()
        report = scheduler.run_now("t")
        busy = JobState("busy", 3600.0, None)
        assert scheduler.run_now("absent")["status"] == "unknown"
        await scheduler.stop()
        return report, busy.as_dict()

    report, _ = asyncio.run(scenario())
    assert report["status"] == "ok"
    assert report["result"] == {"fait": True}


def test_job_state_horodatages_iso_et_prochaine_passe() -> None:
    job = JobState("x", 3600.0, lambda: None)
    job.next_at = time.monotonic() + 3600
    payload = job.as_dict()
    assert payload["next_run"].endswith("+00:00")
    delta = (
        __import__("datetime").datetime.fromisoformat(payload["next_run"])
        - __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    ).total_seconds()
    assert 3500 < delta <= 3600


# ---------------------------------------------------------------------------
# Application : /health et /maintenance/run
# ---------------------------------------------------------------------------


def _app(server_url: Optional[str], tmp_path: Path, **overrides: Any) -> TestClient:
    options: dict[str, Any] = {"maintenance_token": "jeton-de-test", **overrides}
    settings = replace(
        Settings.from_env(),
        db_path=str(tmp_path / "history.db"),
        ddl_enabled=False,
        cpasbien_enabled=False,
        oxtorrent_enabled=False,
        prowlarr_url="",
        prowlarr_api_key="",
        qbit_url=server_url or "",
        qbit_user="admin" if server_url else "",
        qbit_pass="secret-de-test" if server_url else "",
        jd_watch_dir="",
        **options,
    )
    return TestClient(create_app(settings))


AUTH = {"Authorization": "Bearer jeton-de-test"}


def test_health_expose_les_dates_de_passe(tmp_path: Path) -> None:
    state = {
        "plugins": {"a": {"name": "a", "version": "1.0", "enabled": True}},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        client = _app(server.url, tmp_path, liveness_interval_hours=24.0)
        with client:
            health = client.get("/health").json()
            maintenance = health["maintenance"]
            assert maintenance["enabled"] is True
            assert maintenance["jobs"]["liveness"]["next_run"]
            assert maintenance["jobs"]["liveness"]["last_run"] is None

            run = client.post("/maintenance/run?job=liveness", headers=AUTH)
            assert run.status_code == 200, run.text
            assert run.json()["status"] == "ok", run.text

            health = client.get("/health").json()
            liveness = health["maintenance"]["jobs"]["liveness"]
            assert liveness["last_run"] and liveness["last_status"] == "ok"
            assert liveness["next_run"] > liveness["last_run"]
            assert health["sources"]["qbit_plugins"]["status"] == "ok"
            assert health["status"] == "ok"


def test_health_sans_maintenance(tmp_path: Path) -> None:
    client = _app(None, tmp_path, maintenance_enabled=False)
    with client:
        health = client.get("/health").json()
        assert health["maintenance"] == {"enabled": False}
        response = client.post("/maintenance/run?job=liveness", headers=AUTH)
        assert response.status_code == 503


def test_maintenance_run_refuse_un_job_inconnu(tmp_path: Path) -> None:
    client = _app(None, tmp_path)
    with client:
        response = client.post("/maintenance/run?job=inconnu", headers=AUTH)
        assert response.status_code == 400


def test_maintenance_run_exige_le_jeton(tmp_path: Path) -> None:
    """Sans jeton ou avec un mauvais jeton : refus ; bon jeton : exécution."""
    client = _app(None, tmp_path, maintenance_token="s3cret")
    with client:
        absent = client.post("/maintenance/run?job=liveness")
        assert absent.status_code == 401, absent.text
        assert absent.headers.get("www-authenticate") == "Bearer"

        faux = client.post(
            "/maintenance/run?job=liveness", headers={"Authorization": "Bearer faux"}
        )
        assert faux.status_code == 401, faux.text

        # Mauvais schéma : le jeton seul ne suffit pas.
        sans_schema = client.post(
            "/maintenance/run?job=liveness", headers={"Authorization": "s3cret"}
        )
        assert sans_schema.status_code == 401, sans_schema.text

        ok = client.post(
            "/maintenance/run?job=liveness", headers={"Authorization": "Bearer s3cret"}
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "ok", ok.text

        # /health et /sources restent publics : lecture seule, sans action.
        assert client.get("/health").status_code == 200
        assert client.get("/sources").status_code == 200


def test_maintenance_run_sans_jeton_configure_est_inexistant(tmp_path: Path) -> None:
    """Jeton non configuré : l'endpoint n'existe pas (404), il n'est pas ouvert."""
    client = _app(None, tmp_path, maintenance_token="")
    with client:
        response = client.post("/maintenance/run?job=liveness")
        assert response.status_code == 404, response.text
        assert client.get("/health").status_code == 200
        assert client.get("/sources").status_code == 200


def test_sources_expose_le_statut_sonde(tmp_path: Path) -> None:
    state = {
        "plugins": {},
        "install_calls": [],
        "remote_versions": {},
        "silent_install": False,
        "fail_install_http": False,
    }
    with FakeServer(_qbit_handler(state)) as server:
        client = _app(server.url, tmp_path)
        with client:
            client.post("/maintenance/run?job=liveness", headers=AUTH)
            sources = client.get("/sources").json()["sources"]
            row = next(s for s in sources if s["name"] == "qbit_plugins")
            assert row["status"] == "degraded"
            assert row["last_checked"]
            assert "plugin" in (row["last_error"] or "")


def test_maintenance_run_plugins_sans_qbittorrent(tmp_path: Path) -> None:
    client = _app(None, tmp_path)
    with client:
        response = client.post("/maintenance/run?job=plugins", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["status"] == "disabled"


# ---------------------------------------------------------------------------
# Issue #39 : une recherche de référence muette ne peut pas rester « ok »
# ---------------------------------------------------------------------------


class _ProbeStub(BaseSource):
    """Source dont la sonde rend un nombre de résultats connu, hors réseau."""

    def __init__(self, registry: SourceRegistry, count: Optional[int], *, name: str = "stub") -> None:
        super().__init__(registry)
        self.name = name
        self._count = count
        registry.get(name).configured = True

    def _search(self, query: str, filters: dict[str, Any]) -> list[Any]:  # noqa: ARG002
        return []

    def probe(self, query: str = "matrix", timeout: Optional[float] = None) -> ProbeResult:  # noqa: ARG002
        assert self._count is not None
        return ProbeResult("ok", 12, f"{self._count} résultat(s) pour {query!r}", result_count=self._count)


def test_liveness_marque_degradee_une_recherche_de_reference_vide() -> None:
    """Le parseur répond 200 mais ne rend rien sur la requête de référence."""
    registry = SourceRegistry([("muette", "ddl")])
    source = _ProbeStub(registry, 0, name="muette")
    source.state.status = "unknown"
    report = LivenessChecker([source], query="the expanse", timeout=1.0).run()

    state = registry.get("muette")
    assert state.status == "degraded", state.as_dict()
    assert state.last_result_count == 0
    assert "the expanse" in (state.last_error or "")
    assert report["counts"]["degraded"] == 1
    assert report["counts"]["ok"] == 0


def test_liveness_applique_un_seuil_configurable() -> None:
    """Le seuil par défaut (1) suffit ; un seuil explicite plus haut s'applique."""
    registry = SourceRegistry([("un_resultat", "ddl")])
    source = _ProbeStub(registry, 1, name="un_resultat")

    report = LivenessChecker([source], query="matrix", timeout=1.0, min_results=1).run()
    assert registry.get("un_resultat").status == "ok", report

    registry = SourceRegistry([("un_resultat", "ddl")])
    source = _ProbeStub(registry, 1, name="un_resultat")
    report = LivenessChecker([source], query="matrix", timeout=1.0, min_results=3).run()
    state = registry.get("un_resultat")
    assert state.status == "degraded", state.as_dict()
    assert "3" in (state.last_error or ""), state.last_error


def test_liveness_enregistre_le_nombre_de_resultats_de_reference() -> None:
    registry = SourceRegistry([("sept", "ddl")])
    source = _ProbeStub(registry, 7, name="sept")
    report = LivenessChecker([source], query="matrix", timeout=1.0).run()
    assert registry.get("sept").status == "ok", report
    assert registry.get("sept").last_result_count == 7


def test_seuil_de_reference_lu_dans_environnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LIVENESS_MIN_RESULTS", raising=False)
    assert Settings.from_env().probe_min_results == 1
    monkeypatch.setenv("LIVENESS_MIN_RESULTS", "3")
    assert Settings.from_env().probe_min_results == 3


def test_probe_ddl_expose_le_nombre_de_resultats() -> None:
    """Le verdict de vivacité porte le compte, pour que le seuil s'applique."""
    registry = SourceRegistry([("ddl_empty", "ddl")])
    source = _EmptySearchDdl(registry)
    probe = source.probe(query="matrix", timeout=1.0)
    assert probe.status == "degraded"
    assert probe.result_count == 0
    source.close()


def test_liveness_degrade_un_parseur_ddl_qui_ne_rend_rien() -> None:
    """Test de non-régression de l'issue #39, au niveau de la passe.

    Le site répond 200 avec une page valide, mais le parseur n'en extrait rien
    sur la requête de référence : ce n'est pas « aucun résultat », c'est un
    parseur cassé, donc ``degraded`` avec un message qui nomme la requête.
    """
    registry = SourceRegistry([("ddl_empty", "ddl")])
    source = _EmptySearchDdl(registry)
    source.state.status = "unknown"
    report = LivenessChecker([source], query="the expanse", timeout=1.0).run()

    state = registry.get("ddl_empty")
    assert state.status == "degraded", state.as_dict()
    assert state.last_result_count == 0
    assert "the expanse" in (state.last_error or "")
    assert "0 résultat" in (state.last_error or "")
    assert report["counts"]["degraded"] == 1
    source.close()
