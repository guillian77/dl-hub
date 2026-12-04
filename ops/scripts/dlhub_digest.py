#!/usr/bin/env python3
"""Digest du matin : état réel de dl-hub, du dépôt et des téléchargements."""
from __future__ import annotations

import os


def _load_env_file(path: str = "/opt/data/dl-hub.env") -> None:
    """Complète les variables manquantes depuis le fichier d'environnement local."""
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key and value:
                os.environ.setdefault(key.strip(), value.strip())
    except OSError:
        pass


_load_env_file()

import json
import os
import urllib.request

ENV = "/opt/data/.env"
DLHUB = os.environ.get("DLHUB_URL", "http://127.0.0.1:8089")
QB = os.environ.get("QBIT_URL", "http://127.0.0.1:8080")
REPO = "guillian77/dl-hub"


def token() -> str:
    for line in open(ENV, encoding="utf-8"):
        if line.startswith("GITHUB_TOKEN="):
            return line.split("=", 1)[1].strip()
    return ""


def get(url: str, headers: dict | None = None, timeout: float = 20.0):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "dl-hub-digest"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def main() -> None:
    lines = ["**dl-hub — point du matin**"]

    # service
    try:
        health = get(f"{DLHUB}/health")
        lines.append(f"Service : v{health.get('version')} — joignable")
        srcs = health.get("sources") or {}
        bad = [n for n, s in srcs.items() if s.get("status") in ("error", "degraded")]
        lines.append("Sources : " + (", ".join(f"{n}={s.get('status')}" for n, s in srcs.items()) or "aucune"))
        if bad:
            lines.append("⚠️ à surveiller : " + ", ".join(bad))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"⚠️ Service injoignable : {exc}")

    # interface web
    for path in ("/ui", "/ui/history"):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{DLHUB}{path}", headers={"User-Agent": "digest"}), timeout=10) as r:
                lines.append(f"Interface {path} : HTTP {r.status}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Interface {path} : ÉCHEC ({exc})")

    # dépôt
    try:
        tok = token()
        h = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "User-Agent": "digest"}
        issues = [i for i in get(f"https://api.github.com/repos/{REPO}/issues?state=open&per_page=50", h) if "pull_request" not in i]
        prs = get(f"https://api.github.com/repos/{REPO}/pulls?state=open&per_page=20", h)
        lines.append(f"Dépôt : {len(issues)} issue(s) ouverte(s), {len(prs)} PR ouverte(s)")
        if issues:
            lines.append("  " + ", ".join(f"#{i['number']}" for i in issues[:8]))
    except Exception as exc:  # noqa: BLE001
        lines.append(f"Dépôt : lecture impossible ({exc})")

    # téléchargements
    try:
        torrents = [t for t in get(f"{QB}/api/v2/torrents/info") if "expanse" in (t.get("name") or "").lower()]
        if not torrents:
            lines.append("Torrents Expanse : aucun")
        for t in torrents:
            lines.append(
                f"  {t['name'][:46]} : {round(t.get('progress', 0) * 100, 1)}% "
                f"({t.get('num_seeds', 0)} pairs, {t['state']})"
            )
    except Exception as exc:  # noqa: BLE001
        lines.append(f"qBittorrent : lecture impossible ({exc})")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
