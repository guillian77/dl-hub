#!/usr/bin/env python3
"""Prend le résultat numéro N de la dernière recherche dl-hub.

Usage :
    dlhub_grab.py 3          # prend le 3e résultat affiché
    dlhub_grab.py --list     # rappelle la liste mémorisée

Le numéro vient de dlhub_search.py ; la correspondance est relue dans
/opt/data/cache/dl-hub-last.json, donc l'appel peut se faire dans un tour suivant.
"""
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
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("DLHUB_URL", "http://127.0.0.1:8089")
LAST = "/opt/data/cache/dl-hub-last.json"


def load() -> dict:
    try:
        with open(LAST, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        print("Aucune recherche récente mémorisée : lancez dlhub_search.py d'abord.")
        raise SystemExit(1)


def main() -> int:
    if not LAST or len(sys.argv) < 2:
        print(__doc__)
        return 1

    state = load()

    if sys.argv[1] == "--list":
        for r in state["results"]:
            print(f"{r['index']}. [{r['kind']}] {r['title'][:70]} ({r['source']})")
        return 0

    try:
        wanted = int(sys.argv[1])
    except ValueError:
        print("Indiquez un numéro de résultat.")
        return 1

    match = next((r for r in state["results"] if r["index"] == wanted), None)
    if match is None:
        print(f"Numéro {wanted} absent de la dernière recherche (1 à {len(state['results'])}).")
        return 1

    req = urllib.request.Request(
        f"{BASE}/grab",
        data=json.dumps({"result_id": match["result_id"]}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "dl-hub-cli"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as exc:  # noqa: F821
        detail = exc.read().decode("utf-8", "replace")[:300]
        print(f"Échec (HTTP {exc.code}) : {detail}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Échec : {exc}")
        return 1

    label = body.get("title") or match["title"]
    status = body.get("status")
    target = body.get("target")
    if status in ("added", "duplicate"):
        print(f"**{label}** → {status} ({target})")
        if body.get("info_hash"):
            print(f"hash : `{body['info_hash']}`")
        if body.get("path"):
            print(f"fichier : `{body['path']}`")
    else:
        print(f"**{label}** → {status} : {body.get('message') or body}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
