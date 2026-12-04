#!/usr/bin/env python3
"""Résumé d'avancement dl-hub pour Discord.

N'affiche quelque chose que si l'état du dépôt a changé depuis le dernier tick.
Sortie vide = rien n'est envoyé (motif watchdog).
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

REPO = "guillian77/dl-hub"
STATE = "/opt/data/cache/dl-hub-status-state.json"
ENV = "/opt/data/.env"


def token() -> str:
    for line in open(ENV, encoding="utf-8"):
        if line.startswith("GITHUB_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("GITHUB_TOKEN absent")


def api(path: str, tok: str):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}{path}",
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "dl-hub-status",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def snapshot(tok: str) -> dict:
    commits = api("/commits?per_page=1", tok)
    head = commits[0] if commits else {}
    prs = api("/pulls?state=open&per_page=20", tok)
    issues = [i for i in api("/issues?state=open&per_page=50", tok) if "pull_request" not in i]
    return {
        "sha": head.get("sha", ""),
        "msg": (head.get("commit", {}).get("message", "") or "").split("\n")[0],
        "prs": [[p["number"], p["title"]] for p in sorted(prs, key=lambda p: p["number"])],
        "issues": sorted(i["number"] for i in issues),
        "issue_titles": {i["number"]: i["title"] for i in issues},
    }


def main() -> None:
    tok = token()
    try:
        now = snapshot(tok)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        print(f"**dl-hub** — impossible d'interroger GitHub : {exc}")
        return

    try:
        old = json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        old = None

    comparable = {k: now[k] for k in ("sha", "prs", "issues")}
    if old is not None and {k: old.get(k) for k in comparable} == comparable:
        return  # rien de neuf : sortie vide, aucun message

    lines = [f"**dl-hub** — {datetime.now(timezone.utc).astimezone().strftime('%H:%M')}"]
    lines.append(f"Commit : `{now['sha'][:8]}` {now['msg'][:70]}")
    if now["prs"]:
        lines.append("PR ouvertes : " + ", ".join(f"#{n} {t[:40]}" for n, t in now["prs"]))
    else:
        lines.append("PR ouvertes : aucune")
    if now["issues"]:
        shown = now["issues"][:4]
        more = "" if len(now["issues"]) == len(shown) else f" (+{len(now['issues']) - len(shown)})"
        lines.append(f"Issues ouvertes ({len(now['issues'])}){more} : " + ", ".join(f"#{n}" for n in shown))
    else:
        lines.append("Issues ouvertes : aucune")

    if old is not None:
        if old.get("sha") != now["sha"]:
            lines.append("Nouveau commit poussé.")
        added = set(now["issues"]) - set(old.get("issues") or [])
        closed = set(old.get("issues") or []) - set(now["issues"])
        if added:
            lines.append("Nouvelles issues : " + ", ".join(f"#{n}" for n in sorted(added)))
        if closed:
            lines.append("Issues fermées : " + ", ".join(f"#{n}" for n in sorted(closed)))

    print("\n".join(lines))
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(comparable, fh)


if __name__ == "__main__":
    main()
