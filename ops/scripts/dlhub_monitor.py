#!/usr/bin/env python3
"""Surveille les téléchargements The Expanse et récupère toute meilleure source VFF.

- Suit les torrents déjà lancés (progression, pairs) dans qBittorrent.
- Cherche périodiquement des sources VFF torrent avec des seeders, et des sources
  DDL ; ajoute celles qui sont nouvelles et vivantes.
- Silencieux si rien ne change et si rien de nouveau : la sortie vide n envoie
  aucun message.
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
import re
import urllib.parse
import urllib.request

DLHUB = os.environ.get("DLHUB_URL", "http://127.0.0.1:8089")
QB = os.environ.get("QBIT_URL", "http://127.0.0.1:8080")
STATE = "/opt/data/cache/dl-hub-monitor-state.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
QUERIES = ["the expanse s04 vff"]
CATEGORY = "dl-hub"


def qb(path: str):
    with urllib.request.urlopen(urllib.request.Request(f"{QB}{path}", headers=UA), timeout=20) as r:
        return json.load(r)


def dlhub_search(query: str, kind: str) -> list[dict]:
    req = urllib.request.Request(
        f"{DLHUB}/search",
        data=json.dumps({"query": query, "kind": kind}).encode(),
        headers={"Content-Type": "application/json", **UA},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r).get("results") or []
    except Exception:
        return []


def magnet_of(result: dict) -> str | None:
    if result.get("magnet"):
        return result["magnet"]
    page = result.get("url") or ""
    if not page.startswith("http"):
        return None
    try:
        html = urllib.request.urlopen(urllib.request.Request(page, headers=UA), timeout=40).read().decode("utf-8", "replace")
    except Exception:
        return None
    match = re.search(r"magnet:\?xt=urn:btih:[^\"']+", html)
    return match.group(0) if match else None


def add_torrent(magnet: str) -> str:
    data = urllib.parse.urlencode({"urls": magnet, "category": CATEGORY}).encode()
    req = urllib.request.Request(
        f"{QB}/api/v2/torrents/add", data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", **UA}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")[:200]


def main() -> None:
    try:
        state = json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        state = {"known": [], "seasons": {}, "seen_titles": []}

    known = set(state.get("known") or [])
    lines: list[str] = []

    # 1. état des torrents déjà ajoutés
    try:
        torrents = qb("/api/v2/torrents/info")
    except Exception:
        torrents = []
    present_hashes = {t["hash"].lower() for t in torrents}
    progress = {}
    for t in torrents:
        if "expanse" not in (t.get("name") or "").lower():
            continue
        key = t["hash"]
        pct = round(t.get("progress", 0) * 100, 1)
        progress[key] = pct
        previous = state["seasons"].get(key)
        done = pct >= 100
        if previous is None or abs(pct - float(previous)) >= 1 or (done and float(previous) < 100):
            lines.append(f"`{t['name'][:52]}` : {pct}% ({t.get('num_seeds', 0)} pairs, {t['state']})")
        state["seasons"][key] = pct

    # 2. nouvelles sources VFF vivantes (torrent)
    seen_titles = set(state.get("seen_titles") or [])
    for query in QUERIES:
        for r in dlhub_search(query, "torrent"):
            title = r.get("title") or ""
            if "expanse" not in title.lower():
                continue
            if not re.search(r"vff|truefrench|french|vfq", title, re.IGNORECASE):
                continue
            seeders = r.get("seeders") or 0
            if seeders < 1:
                continue
            if title in seen_titles:
                continue
            if (r.get("info_hash") or "").lower() in present_hashes:
                seen_titles.add(title)
                continue
            magnet = magnet_of(r)
            seen_titles.add(title)
            if not magnet:
                continue
            try:
                add_torrent(magnet)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"Échec d'ajout pour « {title[:50]} » : {exc}")
                continue
            lines.append(f"**Nouvelle source VFF lancée** : {title[:60]} ({seeders} seed)")
            known.add(title)

    # 3. nouvelles sources VFF en DDL (séries : actif une fois l'issue #41 corrigée)
    for query in QUERIES:
        for r in dlhub_search(query, "ddl"):
            title = r.get("title") or ""
            if "expanse" not in title.lower() or not r.get("url"):
                continue
            if not re.search(r"vff|truefran|french|multi", title + " " + str(r.get("language")), re.IGNORECASE):
                continue
            key = "ddl:" + title
            if key in seen_titles:
                continue
            try:
                req = urllib.request.Request(
                    f"{DLHUB}/grab",
                    data=json.dumps({"result_id": r["result_id"]}).encode(),
                    headers={"Content-Type": "application/json", **UA},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=180) as resp:
                    body = json.load(resp)
                lines.append(f"**DDL lancé** : {title[:60]} → {body.get('status')}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"Échec DDL pour « {title[:50]} » : {exc}")
            seen_titles.add(key)

    state["known"] = sorted(known)
    state["seen_titles"] = sorted(seen_titles)[-200:]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)

    if lines:
        print("\n".join(lines))


if __name__ == "__main__":
    main()
