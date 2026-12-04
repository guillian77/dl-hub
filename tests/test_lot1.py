"""Tests du lot 1 (socle torrent).

Deux familles :
- tests unitaires / d'intégration contre de faux serveurs HTTP locaux
  (aucun accès réseau externe, aucun identifiant réel) ;
- tests e2e réels, automatiquement sautés tant que QBIT_URL / PROWLARR_URL
  ne sont pas fournis.

Lancement : python -m pytest -q
"""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

# Évite qu'un import de app.main ne crée la base par défaut dans le dépôt.
os.environ.setdefault("DLHUB_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="dlhub-import-"), "import.db"))

from app.clients.qbittorrent import QbitClient  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app, _dedupe  # noqa: E402
from app.models import Result  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
QBIT_FIXTURE = json.loads((FIXTURES / "qbit_search_results.json").read_text(encoding="utf-8"))
PROWLARR_FIXTURE = json.loads((FIXTURES / "prowlarr_search.json").read_text(encoding="utf-8"))

QBIT_USER = "admin"
QBIT_PASS = "secret-de-test"
PROWLARR_KEY = "cle-prowlarr-de-test"


class FakeUpstream:
    """Petit serveur HTTP local, jette le port à la fin du test."""

    def __init__(self, handler: type[BaseHTTPRequestHandler]) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def __enter__(self) -> "FakeUpstream":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _make_qbit_handler(state: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
    class QbitHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:  # silence
            pass

        def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain", headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _read_form(self) -> dict[str, list[str]]:
            length = int(self.headers.get("Content-Length", "0"))
            return parse_qs(self.rfile.read(length).decode("utf-8"))

        def _authed(self) -> bool:
            return f"SID={state['sid']}" in (self.headers.get("Cookie") or "")

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/v2/auth/login":
                form = self._read_form()
                valid = (
                    form.get("username", [""])[0] == state["user"]
                    and form.get("password", [""])[0] == state["pass"]
                )
                if state["fail_login"] or not valid:
                    return self._send(200, b"Fails.")
                state["logins"] += 1
                return self._send(
                    200, b"Ok.", headers={"Set-Cookie": f"SID={state['sid']}; Path=/"}
                )
            if not self._authed():
                # Consomme le corps pour ne pas désynchroniser la connexion keep-alive.
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                return self._send(403, b"Forbidden")
            if path == "/api/v2/search/start":
                state["last_query"] = self._read_form().get("pattern", [""])[0]
                return self._send(200, json.dumps({"id": 1}).encode(), "application/json")
            if path == "/api/v2/torrents/add":
                form = self._read_form()
                url = form.get("urls", [""])[0]
                torrent_hash = url.split("btih:")[1].split("&")[0].lower() if "btih:" in url else url
                state["torrents"].append(
                    {
                        "hash": torrent_hash,
                        "savepath": form.get("savepath", [""])[0],
                        "category": form.get("category", [""])[0],
                        "name": torrent_hash,
                    }
                )
                return self._send(200, b"Ok.")
            return self._send(404, b"not found")

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if not self._authed():
                return self._send(403, b"Forbidden")
            if path == "/api/v2/search/results":
                payload = {"status": "Stopped", "results": state["results"], "total": len(state["results"])}
                return self._send(200, json.dumps(payload).encode(), "application/json")
            if path == "/api/v2/torrents/info":
                return self._send(200, json.dumps(state["torrents"]).encode(), "application/json")
            return self._send(404, b"not found")

    return QbitHandler


def _make_prowlarr_handler(state: dict[str, Any]) -> type[BaseHTTPRequestHandler]:
    class ProwlarrHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/v1/search":
                return self._send(404, b"not found")
            if self.headers.get("X-Api-Key") != state["key"]:
                return self._send(401, b"unauthorized")
            state["last_query"] = parse_qs(parsed.query).get("query", [""])[0]
            return self._send(200, json.dumps(state["results"]).encode(), "application/json")

    return ProwlarrHandler


@pytest.fixture
def qbit_server() -> Any:
    state: dict[str, Any] = {
        "user": QBIT_USER,
        "pass": QBIT_PASS,
        "fail_login": False,
        "sid": "fakesid",
        "logins": 0,
        "results": QBIT_FIXTURE,
        "torrents": [],
        "last_query": None,
    }
    with FakeUpstream(_make_qbit_handler(state)) as server:
        server.state = state
        yield server


@pytest.fixture
def prowlarr_server() -> Any:
    state: dict[str, Any] = {"key": PROWLARR_KEY, "results": PROWLARR_FIXTURE, "last_query": None}
    with FakeUpstream(_make_prowlarr_handler(state)) as server:
        server.state = state
        yield server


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
        "http_timeout": 5.0,
        "search_timeout": 10.0,
    }
    values.update(overrides)
    return Settings(**values)


def make_client(tmp_path: Path, **overrides: Any) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path, **overrides)))


def full_settings(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> Settings:
    return make_settings(
        tmp_path,
        qbit_url=qbit_server.url,
        qbit_user=QBIT_USER,
        qbit_pass=QBIT_PASS,
        prowlarr_url=prowlarr_server.url,
        prowlarr_api_key=PROWLARR_KEY,
    )


def test_search_returns_results_from_both_sources(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        response = client.post("/search", json={"query": "andor"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] >= 2
        sources = {result["source"] for result in payload["results"]}
        assert sources == {"qbit_plugins", "prowlarr"}
        for result in payload["results"]:
            assert result["title"]
            assert result["source"] in {"qbit_plugins", "prowlarr"}
            assert result["kind"] == "torrent"
            assert result["size"] is not None
            assert result["seeders"] is not None
            assert result["leechers"] is not None
            assert result["url"]
            assert result["result_id"]
        with_magnet = [r for r in payload["results"] if r["magnet"]]
        assert with_magnet
        assert payload["sources"]["qbit_plugins"]["status"] == "ok"
        assert payload["sources"]["prowlarr"]["status"] == "ok"
        assert qbit_server.state["last_query"] == "andor"
        assert prowlarr_server.state["last_query"] == "andor"


def test_dedupe_same_title_across_sources(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    """Deux torrents distincts (info-hash différents) ne sont jamais fusionnés.

    La fusion sur le titre seul faisait disparaître le torrent qBittorrent
    (hash aaaa…, 500 seeders) au profit du résultat Prowlarr (hash dddd…, 800).
    """
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        payload = client.post("/search", json={"query": "andor"}).json()
    title = "Andor S01E01 1080p FRENCH WEB-DL"
    matches = [r for r in payload["results"] if r["title"] == title]
    assert len(matches) == 2
    assert {r["info_hash"] for r in matches} == {"a" * 40, "d" * 40}
    assert len({r["result_id"] for r in matches}) == 2


def test_dedupe_cle_info_hash_puis_url_jamais_titre_seul() -> None:
    hex_a = "a" * 40
    hex_d = "d" * 40

    # Même info-hash, titres différents : un seul résultat, le mieux seedé.
    same_hash = _dedupe(
        [
            Result(
                title="Serie S01E01 1080p",
                source="qbit_plugins",
                info_hash=hex_a,
                magnet=f"magnet:?xt=urn:btih:{hex_a}",
                seeders=10,
                url="https://tracker.example/1",
            ),
            Result(
                title="Serie - S01E01 (1080p)",
                source="prowlarr",
                info_hash=hex_a.upper(),
                magnet=f"magnet:?xt=urn:btih:{hex_a.upper()}",
                seeders=900,
                url="https://indexer.example/1",
            ),
        ]
    )
    assert len(same_hash) == 1
    assert same_hash[0].seeders == 900

    # Titres identiques, info-hash différents et renseignés : deux résultats.
    distinct = _dedupe(
        [
            Result(
                title="Serie S01E01 1080p",
                source="qbit_plugins",
                info_hash=hex_a,
                magnet=f"magnet:?xt=urn:btih:{hex_a}",
                seeders=10,
                url="https://tracker.example/1",
            ),
            Result(
                title="Serie S01E01 1080p",
                source="prowlarr",
                info_hash=hex_d,
                magnet=f"magnet:?xt=urn:btih:{hex_d}",
                seeders=900,
                url="https://indexer.example/2",
            ),
        ]
    )
    assert len(distinct) == 2
    assert {r.info_hash for r in distinct} == {hex_a, hex_d}

    # Ni info-hash ni aimant : repli sur le titre normalisé / l'URL normalisée.
    no_hash = _dedupe(
        [
            Result(title="Serie S01E02 720p", source="qbit_plugins", url="https://tracker.example/2"),
            Result(title="serie s01e02 720P !", source="prowlarr", url="https://indexer.example/3"),
        ]
    )
    assert len(no_hash) == 1


def test_dedupe_normalise_hexadecimal_et_base32() -> None:
    hex_hash = "0123456789abcdef" * 2 + "01234567"
    base32_hash = base64.b32encode(bytes.fromhex(hex_hash)).decode("ascii").rstrip("=")
    assert len(base32_hash) == 32
    assert base32_hash.lower() != hex_hash

    merged = _dedupe(
        [
            Result(
                title="Serie S01E03 2160p",
                source="qbit_plugins",
                info_hash=hex_hash,
                magnet=f"magnet:?xt=urn:btih:{hex_hash}",
                seeders=5,
                url="https://tracker.example/3",
            ),
            Result(
                title="Serie S01E03 2160p MULTI",
                source="prowlarr",
                info_hash=base32_hash,
                magnet=f"magnet:?xt=urn:btih:{base32_hash}",
                seeders=50,
                url="https://indexer.example/3",
            ),
        ]
    )
    assert len(merged) == 1
    assert merged[0].seeders == 50


def test_search_sort_by_relevance_then_seeders(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        results = client.post("/search", json={"query": "andor"}).json()["results"]

    # Pertinence décroissante (« andor » présent), puis seeders décroissants.
    assert [(r["title"], r["seeders"]) for r in results] == [
        ("Andor S01E01 1080p FRENCH WEB-DL", 800),
        ("Andor S01E01 1080p FRENCH WEB-DL", 500),
        ("Andor S01E03 2160p MULTI FRENCH", 50),
        ("Andor S01E02 720p VOSTFR HDTV", 30),
        ("The Bear S02 1080p ENGLISH WEB-DL", 120),
        ("Random English Movie 1080p ENGLISH", 5),
    ]


def test_qbit_reauthenticates_once_after_expired_cookie(qbit_server: Any) -> None:
    client = QbitClient(qbit_server.url, QBIT_USER, QBIT_PASS, timeout=2.0)
    try:
        client.login()
        assert qbit_server.state["logins"] == 1

        # Le serveur invalide le cookie : le prochain appel authentifié renvoie 403.
        qbit_server.state["sid"] = "sid-renouvele"
        assert client.search_start("andor") == 1
        assert qbit_server.state["logins"] == 2
    finally:
        client.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_port_env_controls_listening_port(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parent.parent
    port = _free_port()
    assert port != 8089
    env = dict(os.environ)
    env.update(
        {
            "PORT": str(port),
            "HOST": "127.0.0.1",
            "DLHUB_DB_PATH": str(tmp_path / "boot.sqlite3"),
            "PYTHONPATH": str(root),
            "PYTHONUNBUFFERED": "1",
        }
    )
    log_path = tmp_path / "server.log"
    process = subprocess.Popen(
        [sys.executable, "-m", "app.main"],
        cwd=str(root),
        env=env,
        stdout=log_path.open("wb"),
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 20
        status = None
        while time.monotonic() < deadline and process.poll() is None:
            try:
                status = httpx.get(f"http://127.0.0.1:{port}/health", timeout=0.5, trust_env=False).status_code
                break
            except httpx.HTTPError:
                time.sleep(0.15)
        assert process.poll() is None, log_path.read_text(encoding="utf-8", errors="replace")
        assert status == 200, log_path.read_text(encoding="utf-8", errors="replace")
        assert f":{port}" in log_path.read_text(encoding="utf-8", errors="replace")
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - sécurité
            process.kill()
            process.wait(timeout=10)


def test_filters_reduce_results(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        unfiltered = client.post("/search", json={"query": "andor"}).json()["results"]
        by_seeders = client.post("/search", json={"query": "andor", "min_seeders": 100}).json()["results"]
        by_size = client.post("/search", json={"query": "andor", "max_size_gb": 2}).json()["results"]
        french = client.post("/search", json={"query": "andor", "lang": "fr"}).json()["results"]
        english = client.post("/search", json={"query": "andor", "lang": "en"}).json()["results"]
        ddl = client.post("/search", json={"query": "andor", "kind": "ddl"}).json()["results"]

    assert len(unfiltered) == 6
    assert len(by_seeders) < len(unfiltered)
    assert all(r["seeders"] >= 100 for r in by_seeders)
    assert len(by_size) < len(unfiltered)
    assert all(r["size"] <= 2 * 1024**3 for r in by_size)
    assert len(french) < len(unfiltered)
    assert all(r["language"] == "fr" for r in french)
    assert all(r["language"] == "en" for r in english)
    assert ddl == []


def test_qbit_login_failure_is_isolated(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    qbit_server.state["fail_login"] = True
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        response = client.post("/search", json={"query": "andor"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["results"]
        assert {r["source"] for r in payload["results"]} == {"prowlarr"}
        assert payload["sources"]["qbit_plugins"]["status"] == "error"
        assert "QbitAuthError" in payload["sources"]["qbit_plugins"]["last_error"]
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["sources"]["qbit_plugins"]["status"] == "error"


def test_unreachable_prowlarr_does_not_break_search(tmp_path: Path, qbit_server: Any) -> None:
    settings = make_settings(
        tmp_path,
        qbit_url=qbit_server.url,
        qbit_user=QBIT_USER,
        qbit_pass=QBIT_PASS,
        prowlarr_url="http://127.0.0.1:9",
        prowlarr_api_key=PROWLARR_KEY,
        http_timeout=1.0,
    )
    with TestClient(create_app(settings)) as client:
        response = client.post("/search", json={"query": "andor"})
        assert response.status_code == 200
        payload = response.json()
        assert payload["results"]
        assert {r["source"] for r in payload["results"]} == {"qbit_plugins"}
        assert payload["sources"]["prowlarr"]["status"] == "error"
        assert payload["sources"]["prowlarr"]["last_error"]


def test_grab_adds_torrent_then_refuses_duplicate(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        results = client.post("/search", json={"query": "andor"}).json()["results"]
        chosen = next(r for r in results if r["info_hash"] == "d" * 40)
        first = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert first.status_code == 200
        body = first.json()
        assert body["status"] == "added"
        assert body["info_hash"] == "d" * 40

        torrents = qbit_server.state["torrents"]
        assert len(torrents) == 1
        assert torrents[0]["hash"] == "d" * 40
        assert torrents[0]["category"] == "dl-hub"
        assert torrents[0]["savepath"] == "/downloads/torrents"

        second = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert second.status_code == 200
        duplicate = second.json()
        assert duplicate["status"] == "duplicate"
        assert "déjà téléchargé le" in duplicate["message"]
        assert duplicate["added_at"] == body["added_at"]
        assert len(qbit_server.state["torrents"]) == 1

        history = client.get("/history?limit=30").json()
        assert history["count"] == 1
        row = history["downloads"][0]
        assert row["hash"] == "d" * 40
        assert row["title"] == chosen["title"]
        assert row["source"] == chosen["source"]
        assert row["kind"] == "torrent"
        assert row["target"] == "qbittorrent"
        assert row["status"] == "added"


def test_history_most_recent_first(tmp_path: Path, qbit_server: Any, prowlarr_server: Any) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        results = client.post("/search", json={"query": "andor"}).json()["results"]
        first = next(r for r in results if r["info_hash"] == "b" * 40)
        second = next(r for r in results if r["info_hash"] == "c" * 40)
        assert client.post("/grab", json={"result_id": first["result_id"]}).json()["status"] == "added"
        assert client.post("/grab", json={"result_id": second["result_id"]}).json()["status"] == "added"
        history = client.get("/history?limit=30").json()
        assert history["count"] == 2
        assert history["downloads"][0]["hash"] == "c" * 40
        assert history["downloads"][1]["hash"] == "b" * 40
        limited = client.get("/history?limit=1").json()
        assert limited["count"] == 1


def test_grab_unknown_result_id(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path))) as client:
        response = client.post("/grab", json={"result_id": "inconnu"})
    assert response.status_code == 404


def test_health_and_sources_without_configuration(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path))) as client:
        health = client.get("/health")
        assert health.status_code == 200
        payload = health.json()
        assert set(payload["sources"]) == {"qbit_plugins", "prowlarr"}
        assert all(state["status"] == "disabled" for state in payload["sources"].values())
        sources = client.get("/sources").json()["sources"]
        assert [s["name"] for s in sources] == ["qbit_plugins", "prowlarr"]
        search = client.post("/search", json={"query": "andor"})
        assert search.status_code == 200
        assert search.json()["count"] == 0


def test_no_secret_literal_in_code() -> None:
    app_dir = Path(__file__).resolve().parent.parent / "app"
    contents = {path.name: path.read_text(encoding="utf-8") for path in app_dir.rglob("*.py")}
    joined = "\n".join(contents.values())
    assert QBIT_PASS not in joined
    assert PROWLARR_KEY not in joined
    assert 'password="' not in joined
    # La clé Prowlarr n'apparaît que comme en-tête construit depuis la config.
    for name, text in contents.items():
        if name != "prowlarr.py":
            assert "X-Api-Key" not in text


# --------------------------------------------------------------------------
# Tests e2e réels : sautés tant que les services ne sont pas configurés.
# --------------------------------------------------------------------------

needs_qbit = pytest.mark.skipif(
    not os.environ.get("QBIT_URL"),
    reason="e2e réel qBittorrent : QBIT_URL absent",
)
needs_prowlarr = pytest.mark.skipif(
    not os.environ.get("PROWLARR_URL"),
    reason="e2e réel Prowlarr : PROWLARR_URL absent",
)


@needs_qbit
def test_e2e_qbit_search() -> None:
    settings = Settings.from_env()
    with TestClient(create_app(settings)) as client:
        payload = client.post("/search", json={"query": "andor"}).json()
        assert payload["sources"]["qbit_plugins"]["status"] == "ok"
        assert any(r["source"] == "qbit_plugins" for r in payload["results"])


@needs_prowlarr
def test_e2e_prowlarr_search() -> None:
    settings = Settings.from_env()
    with TestClient(create_app(settings)) as client:
        payload = client.post("/search", json={"query": "andor"}).json()
        assert payload["sources"]["prowlarr"]["status"] == "ok"
        assert any(r["source"] == "prowlarr" for r in payload["results"])
