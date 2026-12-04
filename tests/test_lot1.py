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

from app.clients.qbittorrent import QbitClient, QbitError  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app, _dedupe  # noqa: E402
from app.models import Result  # noqa: E402
from app.router import RouteError, TorrentRouter  # noqa: E402
from app.sources.qbit_plugins import QbitPluginsSource  # noqa: E402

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
            if path == "/api/v2/search/downloadTorrent":
                form = self._read_form()
                torrent_url = form.get("torrentUrl", [""])[0]
                plugin_name = form.get("pluginName", [""])[0]
                if not torrent_url or not plugin_name:
                    return self._send(400, b"Missing required parameters: torrentUrl, pluginName")
                state["plugin_downloads"].append(
                    {"torrentUrl": torrent_url, "pluginName": plugin_name}
                )
                # qBittorrent répond 200 même quand le plugin n'ajoute rien
                # (URL morte, plugin en échec...) : c'est le cas piégé.
                if not state["ignore_download_torrent"]:
                    state["torrents"].append(
                        {
                            "hash": f"plugin-{plugin_name}",
                            "save_path": "",
                            "category": "",
                            "name": torrent_url,
                        }
                    )
                return self._send(200, b"")
            if path == "/api/v2/torrents/createCategory":
                category = self._read_form().get("category", [""])[0]
                if not category:
                    return self._send(400, b"Missing required parameters: category")
                if category in state["categories"]:
                    return self._send(409, b"Unable to create category")
                state["categories"][category] = {"name": category, "savePath": ""}
                return self._send(200, b"")
            if path in ("/api/v2/torrents/setCategory", "/api/v2/torrents/setLocation"):
                form = self._read_form()
                hashes = [h for h in form.get("hashes", [""])[0].split("|") if h]
                if not hashes:
                    return self._send(400, b"Missing required parameters: hashes")
                if path.endswith("setCategory"):
                    category = form.get("category", [""])[0]
                    if category not in state["categories"]:
                        # qBittorrent refuse une catégorie inexistante.
                        return self._send(409, b"Incorrect category name")
                    for torrent in state["torrents"]:
                        if torrent["hash"] in hashes:
                            torrent["category"] = category
                    return self._send(200, b"")
                if not state["ignore_set_location"]:
                    location = form.get("location", [""])[0]
                    for torrent in state["torrents"]:
                        if torrent["hash"] in hashes:
                            torrent["save_path"] = location
                return self._send(200, b"")
            if path == "/api/v2/torrents/add":
                form = self._read_form()
                url = form.get("urls", [""])[0]
                torrent_hash = url.split("btih:")[1].split("&")[0].lower() if "btih:" in url else url
                if state["add_register"]:
                    state["torrents"].append(
                        {
                            "hash": torrent_hash,
                            "save_path": form.get("savepath", [""])[0],
                            "category": form.get("category", [""])[0],
                            "name": torrent_hash,
                        }
                    )
                # qBittorrent 5.x (WebAPI >= 2.11) : corps JSON. 4.x : « Ok. ».
                if state["add_mode"] == "json":
                    body = {
                        "added_torrent_ids": [torrent_hash],
                        "failure_count": 0,
                        "pending_count": 0,
                        "success_count": 1,
                    }
                    return self._send(200, json.dumps(body).encode(), "application/json")
                if state["add_mode"] == "json_failure":
                    body = {
                        "added_torrent_ids": [],
                        "failure_count": 1,
                        "pending_count": 0,
                        "success_count": 0,
                    }
                    return self._send(200, json.dumps(body).encode(), "application/json")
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
        "plugin_downloads": [],
        "categories": {},
        "ignore_download_torrent": False,
        "ignore_set_location": False,
        "add_mode": "ok",
        "add_register": True,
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
        "grab_timeout": 0.5,
        # Les sources torrent scrapées sont désactivées dans ces tests : ils
        # vérifient le socle qBittorrent/Prowlarr sans aucun accès réseau.
        "cpasbien_enabled": False,
        "oxtorrent_enabled": False,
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


# -- issue #10 : mapping des champs réels de l'API qBittorrent -------------


def test_qbit_plugin_maps_real_api_fields() -> None:
    """La charge réelle de /api/v2/search/results est mappée champ par champ."""
    item = QBIT_FIXTURE[0]
    result = QbitPluginsSource._to_result(item)
    assert result is not None
    assert result.title == "Ubuntu 12 10 Server 64 Bit"
    assert result.source == "qbit_plugins"
    assert result.engine == "limetorrents"
    assert result.seeders == 1413
    assert result.leechers == 34
    assert result.size == 26549944
    assert result.url == item["descrLink"]
    assert result.magnet is None
    assert result.published_at == "2025-12-04T00:13:47+00:00"


def test_qbit_plugin_does_not_read_invented_aliases() -> None:
    """Les anciens noms inventés (seeds/leechs/size) ne sont plus lus."""
    result = QbitPluginsSource._to_result(
        {"fileName": "X", "fileUrl": "https://example/x", "seeds": 9, "leechs": 2, "size": 5}
    )
    assert result is not None
    assert result.seeders is None
    assert result.leechers is None
    assert result.size is None


# -- grab des résultats de plugins : downloadTorrent -----------------------


def test_client_download_torrent_uses_native_endpoint(qbit_server: Any) -> None:
    client = QbitClient(qbit_server.url, QBIT_USER, QBIT_PASS, timeout=2.0)
    try:
        client.download_torrent("https://tracker.example/details/1", "limetorrents")
    finally:
        client.close()
    assert qbit_server.state["plugin_downloads"] == [
        {"torrentUrl": "https://tracker.example/details/1", "pluginName": "limetorrents"}
    ]


def test_grab_qbit_plugin_uses_download_torrent(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    with TestClient(create_app(full_settings(tmp_path, qbit_server, prowlarr_server))) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")
        response = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert response.status_code == 200
        assert response.json()["status"] == "added"

    assert qbit_server.state["plugin_downloads"] == [
        {"torrentUrl": chosen["url"], "pluginName": "limetorrents"}
    ]
    # Un seul torrent ajouté, par le chemin natif du plugin, pas par torrents/add.
    assert [t["hash"] for t in qbit_server.state["torrents"]] == ["plugin-limetorrents"]


def test_grab_plugin_fails_when_qbit_adds_nothing(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    """#13 : downloadTorrent répond 200 sans rien ajouter → le grab échoue.

    Un échec ne doit ni écrire d'historique ni armer l'anti-doublon : une
    nouvelle tentative doit pouvoir aboutir, pas renvoyer « duplicate ».
    """
    qbit_server.state["ignore_download_torrent"] = True
    with TestClient(
        create_app(
            full_settings(tmp_path, qbit_server, prowlarr_server),
            # #40 : le repli aimant existe désormais ; ici on force une page
            # sans aimant pour rester sur le cas « aucune des deux voies ».
            page_fetcher=lambda url: "<html><body>sans aimant</body></html>",
        )
    ) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")

        first = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert first.status_code == 502
        assert "aucun torrent" in first.json()["detail"].lower()

        # L'anti-doublon ne doit pas être armé : deuxième essai = même erreur.
        second = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert second.status_code == 502
        assert second.json()["detail"] == first.json()["detail"]

        history = client.get("/history?limit=30").json()
        assert history["count"] == 0

    assert qbit_server.state["torrents"] == []


def test_grab_plugin_applies_category_and_savepath(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    """#14 : setCategory/setLocation appliqués et vérifiés après l'ajout."""
    settings = make_settings(
        tmp_path,
        qbit_url=qbit_server.url,
        qbit_user=QBIT_USER,
        qbit_pass=QBIT_PASS,
        prowlarr_url=prowlarr_server.url,
        prowlarr_api_key=PROWLARR_KEY,
        savepath="/downloads/verif-grab",
        category="verif-grab",
    )
    with TestClient(create_app(settings)) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")
        response = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert response.status_code == 200
        assert response.json()["status"] == "added"

    torrents = qbit_server.state["torrents"]
    assert len(torrents) == 1
    assert torrents[0]["category"] == "verif-grab"
    assert torrents[0]["save_path"] == "/downloads/verif-grab"
    # La catégorie manquante a été créée, pas silencieusement ignorée.
    assert "verif-grab" in qbit_server.state["categories"]


def test_client_download_torrent_raises_when_savepath_not_applied(
    qbit_server: Any,
) -> None:
    """#14 : si setLocation ne prend pas effet, on lève au lieu de mentir."""
    qbit_server.state["ignore_set_location"] = True
    client = QbitClient(qbit_server.url, QBIT_USER, QBIT_PASS, timeout=2.0)
    try:
        with pytest.raises(QbitError, match="save_path"):
            client.download_torrent(
                "https://tracker.example/details/1",
                "limetorrents",
                savepath="/downloads/verif-grab",
                category="verif-grab",
                timeout=0.5,
                poll_interval=0.1,
            )
    finally:
        client.close()


def test_router_refuses_url_neither_magnet_nor_torrent(qbit_server: Any) -> None:
    client = QbitClient(qbit_server.url, QBIT_USER, QBIT_PASS, timeout=2.0)
    router = TorrentRouter(client)
    try:
        with pytest.raises(RouteError, match="magnet"):
            router.grab(
                Result(title="Page HTML", source="prowlarr", url="https://example/details/1")
            )
        with pytest.raises(RouteError, match="plugin"):
            router.grab(
                Result(
                    title="Plugin sans moteur",
                    source="qbit_plugins",
                    url="https://example/details/2.html",
                )
            )
    finally:
        client.close()
    assert qbit_server.state["torrents"] == []


def test_router_magnet_and_torrent_still_go_through_torrents_add(qbit_server: Any) -> None:
    client = QbitClient(qbit_server.url, QBIT_USER, QBIT_PASS, timeout=2.0)
    router = TorrentRouter(client)
    try:
        router.grab(
            Result(
                title="Andor S01E01",
                source="prowlarr",
                magnet=f"magnet:?xt=urn:btih:{'a' * 40}",
                url=f"magnet:?xt=urn:btih:{'a' * 40}",
            )
        )
        router.grab(
            Result(
                title="Andor S01E02",
                source="prowlarr",
                url="https://indexer.example/andor.torrent",
            )
        )
    finally:
        client.close()
    hashes = [t["hash"] for t in qbit_server.state["torrents"]]
    assert hashes[0] == "a" * 40
    assert hashes[1] == "https://indexer.example/andor.torrent"
    assert qbit_server.state["plugin_downloads"] == []


# -- issue #36 : torrents/add interprète le JSON de qBittorrent 5.x ---------


def _add_client(server: Any, **kwargs: Any) -> QbitClient:
    return QbitClient(
        server.url, QBIT_USER, QBIT_PASS, timeout=2.0, poll_interval=0.05, **kwargs
    )


def test_client_add_torrent_accepts_qbittorrent_5_json_success(qbit_server: Any) -> None:
    """Corps JSON réel de qBittorrent 5.3.1 : succès, pas 502."""
    qbit_server.state["add_mode"] = "json"
    torrent_hash = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"
    client = _add_client(qbit_server, add_timeout=2.0)
    try:
        torrent = client.add_torrent(f"magnet:?xt=urn:btih:{torrent_hash}")
    finally:
        client.close()
    assert torrent["hash"] == torrent_hash
    assert [t["hash"] for t in qbit_server.state["torrents"]] == [torrent_hash]


def test_client_add_torrent_rejects_qbittorrent_5_json_failure(qbit_server: Any) -> None:
    """failure_count >= 1 : échec explicite, corps brut inclus dans le message."""
    qbit_server.state["add_mode"] = "json_failure"
    qbit_server.state["add_register"] = False
    client = _add_client(qbit_server)
    try:
        with pytest.raises(QbitError) as excinfo:
            client.add_torrent("magnet:?xt=urn:btih:" + "b" * 40)
    finally:
        client.close()
    message = str(excinfo.value)
    assert "failure_count=1" in message
    assert "success_count=0" in message
    assert "added_torrent_ids" in message  # corps brut tronqué présent
    assert qbit_server.state["torrents"] == []


def test_client_add_torrent_accepts_legacy_ok_body(qbit_server: Any) -> None:
    """Non-régression qBittorrent 4.x : le corps texte « Ok. » reste un succès."""
    assert qbit_server.state["add_mode"] == "ok"
    torrent_hash = "c" * 40
    client = _add_client(qbit_server)
    try:
        torrent = client.add_torrent(f"magnet:?xt=urn:btih:{torrent_hash}")
    finally:
        client.close()
    assert torrent["hash"] == torrent_hash


def test_client_add_torrent_fails_when_announced_hash_absent(qbit_server: Any) -> None:
    """Succès annoncé mais hash jamais visible dans /torrents/info → échec clair."""
    qbit_server.state["add_mode"] = "json"
    qbit_server.state["add_register"] = False
    torrent_hash = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"
    client = _add_client(qbit_server, add_timeout=0.3)
    try:
        with pytest.raises(QbitError) as excinfo:
            client.add_torrent(f"magnet:?xt=urn:btih:{torrent_hash}")
    finally:
        client.close()
    message = str(excinfo.value)
    assert "absent" in message
    assert torrent_hash in message
    assert "success_count" in message  # la réponse annoncée reste traçable


def test_router_magnet_with_qbittorrent_5_json_returns_added(qbit_server: Any) -> None:
    """Reproduction de #36 : /grab aimant ne doit plus répondre 502."""
    qbit_server.state["add_mode"] = "json"
    torrent_hash = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"
    client = _add_client(qbit_server)
    router = TorrentRouter(client)
    try:
        response = router.grab(
            Result(
                title="Big Buck Bunny",
                source="prowlarr",
                magnet=f"magnet:?xt=urn:btih:{torrent_hash}",
                url=f"magnet:?xt=urn:btih:{torrent_hash}",
            )
        )
    finally:
        client.close()
    assert response["hash"] == torrent_hash
    assert [t["hash"] for t in qbit_server.state["torrents"]] == [torrent_hash]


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


def test_dedupe_meme_titre_hash_distincts_reste_deux() -> None:
    """Deux torrents distincts (info-hash différents) ne sont jamais fusionnés.

    La fusion sur le titre seul faisait disparaître un torrent au profit d'un
    autre : ici les deux info-hash sont renseignés et doivent rester séparés.
    """
    title = "Andor S01E01 1080p FRENCH WEB-DL"
    payload = _dedupe(
        [
            Result(
                title=title,
                source="qbit_plugins",
                info_hash="a" * 40,
                magnet=f"magnet:?xt=urn:btih:{'a' * 40}",
                seeders=500,
                url="https://tracker.example/andor-s01e01",
            ),
            Result(
                title=title,
                source="prowlarr",
                info_hash="d" * 40,
                magnet=f"magnet:?xt=urn:btih:{'d' * 40}",
                seeders=800,
                url="https://indexer.example/andor-s01e01",
            ),
        ]
    )
    assert len(payload) == 2
    assert {r.info_hash for r in payload} == {"a" * 40, "d" * 40}
    assert len({r.result_id for r in payload}) == 2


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
        ("Andor S01E03 2160p MULTI FRENCH", 50),
        ("Ubuntu 12 10 Server 64 Bit", 1413),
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

    assert len(unfiltered) == 4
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
        assert torrents[0]["save_path"] == "/downloads/torrents"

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
        first = next(r for r in results if r["info_hash"] == "c" * 40)
        second = next(r for r in results if r["info_hash"] == "f" * 40)
        assert client.post("/grab", json={"result_id": first["result_id"]}).json()["status"] == "added"
        assert client.post("/grab", json={"result_id": second["result_id"]}).json()["status"] == "added"
        history = client.get("/history?limit=30").json()
        assert history["count"] == 2
        assert history["downloads"][0]["hash"] == "f" * 40
        assert history["downloads"][1]["hash"] == "c" * 40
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


# -- issue #40 : repli par aimant extrait de la page du résultat -------------

MAGNET_HASH = "8bd94f09f86f393425618502603e8e94a4113a9c"
MAGNET_HTML = (
    "<html><body>"
    f'<a href="magnet:?xt=urn:btih:{MAGNET_HASH.upper()}'
    '&amp;dn=The+Expanse+S03E09&amp;tr=udp%3A%2F%2Ftracker.example%3A6969">'
    "Magnet Link</a>"
    "</body></html>"
)


def test_extract_magnet_decodes_html_entities() -> None:
    from app.router import extract_magnet

    magnet = extract_magnet(MAGNET_HTML)
    assert magnet is not None
    assert magnet.startswith("magnet:?xt=urn:btih:")
    assert "&amp;" not in magnet
    assert "dn=The+Expanse+S03E09" in magnet


def test_grab_plugin_falls_back_to_magnet_when_download_torrent_adds_nothing(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    """#40 : downloadTorrent n'ajoute rien mais la page porte un aimant.

    Le grab doit réussir en ajoutant cet aimant par ``torrents/add``, puis
    vérifier le hash dans ``/torrents/info`` — pas seulement répondre 200.
    """
    qbit_server.state["ignore_download_torrent"] = True
    qbit_server.state["add_mode"] = "json"
    pages: list[str] = []

    def fetch_page(url: str) -> str:
        pages.append(url)
        return MAGNET_HTML

    with TestClient(
        create_app(full_settings(tmp_path, qbit_server, prowlarr_server), page_fetcher=fetch_page)
    ) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")
        response = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "added"
        assert body["info_hash"] == MAGNET_HASH
        history = client.get("/history?limit=30").json()
        assert history["count"] == 1

    assert pages == [chosen["url"]]
    assert qbit_server.state["plugin_downloads"] == [
        {"torrentUrl": chosen["url"], "pluginName": "limetorrents"}
    ]
    assert [t["hash"] for t in qbit_server.state["torrents"]] == [MAGNET_HASH]


def test_grab_plugin_fails_cleanly_when_no_magnet_on_page(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    """#40 : downloadTorrent n'ajoute rien et la page n'a aucun aimant.

    Échec explicite 502, aucune ligne d'historique, anti-doublon non armé.
    """
    qbit_server.state["ignore_download_torrent"] = True
    with TestClient(
        create_app(
            full_settings(tmp_path, qbit_server, prowlarr_server),
            page_fetcher=lambda url: "<html><body>aucun lien ici</body></html>",
        )
    ) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")

        first = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert first.status_code == 502
        detail = first.json()["detail"]
        assert "aucun torrent" in detail.lower()
        assert "aimant" in detail.lower()

        second = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert second.status_code == 502
        assert second.json()["detail"] == detail
        assert client.get("/history?limit=30").json()["count"] == 0

    assert qbit_server.state["torrents"] == []


def test_grab_plugin_fails_cleanly_when_page_fetch_fails(
    tmp_path: Path, qbit_server: Any, prowlarr_server: Any
) -> None:
    """#40 : la page est injoignable → échec explicite, pas de grab inventé."""
    qbit_server.state["ignore_download_torrent"] = True

    def broken_fetch(url: str) -> str:
        raise httpx.ConnectTimeout("délai dépassé")

    with TestClient(
        create_app(full_settings(tmp_path, qbit_server, prowlarr_server), page_fetcher=broken_fetch)
    ) as client:
        payload = client.post("/search", json={"query": "ubuntu"}).json()
        chosen = next(r for r in payload["results"] if r["source"] == "qbit_plugins")
        response = client.post("/grab", json={"result_id": chosen["result_id"]})
        assert response.status_code == 502
        assert "aimant" in response.json()["detail"].lower()
        assert client.get("/history?limit=30").json()["count"] == 0

    assert qbit_server.state["torrents"] == []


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


# -- issue #38 : les lignes de diagnostic des plugins ne sont pas des résultats

# Charge réelle remontée par qBittorrent 5.3.1 : le plugin jackett n'a pas de
# clé d'API, et le moteur insère cette ligne dans /search/results.
JACKETT_DIAGNOSTIC_ROW: dict[str, Any] = {
    "descrLink": "https://github.com/qbittorrent/search-plugins/wiki/How-to-configure-Jackett-plugin",
    "engineName": "jackett",
    "fileName": (
        "Jackett: api key error! Right-click this row and select 'Open description "
        "page' to open help. Configuration file: '/config/qBittorrent/nova3/engines/"
        "jackett.json' Search: 'the expanse s01'"
    ),
    "fileSize": -1,
    "fileUrl": "http://127.0.0.1:9117",
    "nbLeechers": -1,
    "nbSeeders": -1,
    "pubDate": 0,
    "siteUrl": "http://127.0.0.1:9117",
}


def test_qbit_plugin_filtre_la_ligne_de_diagnostic_jackett() -> None:
    """La charge exacte de l'issue #38 ne doit jamais devenir un résultat."""
    assert QbitPluginsSource._to_result(JACKETT_DIAGNOSTIC_ROW) is None


@pytest.mark.parametrize(
    "overrides",
    [
        # Taille négative seule : signe d'une ligne fabriquée, pas d'un torrent.
        {"fileSize": -1, "nbSeeders": 5, "fileName": "Un titre plausible"},
        # Seeders négatifs seuls.
        {"nbSeeders": -1, "fileSize": 1234, "fileName": "Un titre plausible"},
        # Message d'erreur connu, même avec des valeurs positives.
        {"fileName": "Plugin error: unable to parse the page", "fileSize": 1, "nbSeeders": 1},
        {"fileName": "No results returned by the search engine", "fileSize": 1, "nbSeeders": 1},
    ],
    ids=["taille-negative", "seeders-negatifs", "plugin-error", "no-results"],
)
def test_qbit_plugin_filtre_les_signatures_de_diagnostic(overrides: dict[str, Any]) -> None:
    item = {
        "descrLink": "https://tracker.example/details/1",
        "engineName": "test",
        "fileUrl": "magnet:?xt=urn:btih:" + "a" * 40,
        "pubDate": 1764807227,
        **overrides,
    }
    assert QbitPluginsSource._to_result(item) is None


def test_qbit_plugin_conserve_un_vrai_resultat_sans_aimant() -> None:
    """Un plugin réel peut rendre une page HTML sans aimant : elle reste valide.

    Verrou explicite : un filtre trop large (exiger un aimant) casserait
    limetorrents, dont la fixture est une vraie réponse d'API.
    """
    result = QbitPluginsSource._to_result(QBIT_FIXTURE[0])
    assert result is not None
    assert result.magnet is None and result.info_hash is None
    assert result.seeders == 1413


def test_qbit_plugin_search_ne_remonte_aucune_ligne_de_diagnostic() -> None:
    """Bout en bout : la ligne Jackett est écartée, le vrai torrent conservé."""

    class _Client:
        def search(self, query: str) -> list[dict[str, Any]]:  # noqa: ARG002
            return [JACKETT_DIAGNOSTIC_ROW, *QBIT_FIXTURE]

    from app.sources.base import SourceRegistry

    registry = SourceRegistry([("qbit_plugins", "torrent")])
    source = QbitPluginsSource(registry, _Client(), configured=True)  # type: ignore[arg-type]
    results = source.search("the expanse s01")
    titles = [result.title for result in results]
    assert titles == ["Ubuntu 12 10 Server 64 Bit"], titles
    assert not any("api key error" in title.lower() for title in titles)
