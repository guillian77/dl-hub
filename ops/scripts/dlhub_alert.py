#!/usr/bin/env python3
"""Alerte Discord sur changement d'état des sources dl-hub.

Silencieux par défaut : ne parle que si une source change de statut ou si le
service devient indisponible. Sortie vide = aucun message envoyé.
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
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = os.environ.get("DLHUB_URL", "http://127.0.0.1:8089")
STATE = "/opt/data/cache/dl-hub-alert-state.json"


def get(path: str, timeout: float = 20.0):
    req = urllib.request.Request(f"{BASE}{path}", headers={"User-Agent": "dl-hub-alert"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def main() -> None:
    try:
        sources = get("/sources").get("sources", [])
        down = False
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        sources, down = [], True

    current = {s["name"]: s.get("status", "?") for s in sources}

    try:
        previous = json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        previous = None

    if down:
        if previous != {"__down__": True}:
            print(
                f"**dl-hub** — {datetime.now(timezone.utc).astimezone().strftime('%H:%M')}\n"
                f"Service injoignable sur `{BASE}`."
            )
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            json.dump({"__down__": True}, open(STATE, "w", encoding="utf-8"))
        return

    if previous == current:
        return

    lines = [f"**dl-hub** — {datetime.now(timezone.utc).astimezone().strftime('%H:%M')}"]
    if previous is None:
        lines.append("Suivi démarré. État des sources : " + ", ".join(f"{k}={v}" for k, v in sorted(current.items())))
    else:
        if previous == {"__down__": True}:
            lines.append("Service de nouveau joignable.")
        else:
            for name in sorted(current):
                old = previous.get(name, "inconnu") if isinstance(previous, dict) else "inconnu"
                new = current[name]
                if old != new:
                    icon = "🔴" if new in ("error",) else "🟠" if new == "degraded" else "🟢" if new == "ok" else "⚪"
                    lines.append(f"{icon} `{name}` : {old} → **{new}**")
        removed = {r for r in (set(previous) - set(current))} if isinstance(previous, dict) else set()
        removed.discard("__down__")
        if removed:
            lines.append("Source(s) disparue(s) : " + ", ".join(sorted(removed)))

    if len(lines) == 1:
        return
    print("\n".join(lines))
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(current, open(STATE, "w", encoding="utf-8"))


if __name__ == "__main__":
    main()
