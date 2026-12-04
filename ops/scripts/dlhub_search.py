#!/usr/bin/env python3
"""Recherche dl-hub en mode conversation : affiche une liste numérotée.

Les résultats sont mémorisés dans /opt/data/cache/dl-hub-last.json, ce qui permet
d'appeler grab.py avec le simple numéro affiché, même dans un tour suivant.

Usage :
    dlhub_search.py "the expanse s01" [--kind torrent|ddl] [--min-seeders N]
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

import argparse
import json
import os
import sys
import urllib.request

BASE = os.environ.get("DLHUB_URL", "http://127.0.0.1:8089")
LAST = "/opt/data/cache/dl-hub-last.json"


def human(size) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    if value < 0:
        return "?"
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            return f"{value:.0f} {unit}" if unit in ("o", "Ko") else f"{value:.1f} {unit}"
        value /= 1024
    return "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--kind", choices=["torrent", "ddl"], default=None)
    ap.add_argument("--min-seeders", type=int, default=None)
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()

    payload = {"query": args.query}
    if args.kind:
        payload["kind"] = args.kind
    if args.min_seeders is not None:
        payload["min_seeders"] = args.min_seeders

    req = urllib.request.Request(
        f"{BASE}/search",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "dl-hub-cli"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001 - message destiné à l'utilisateur
        print(f"Recherche impossible : {exc}")
        return 1

    results = data.get("results") or []
    if not results:
        print(f"Aucun résultat pour « {args.query} » ({data.get('count', 0)} au total).")
        return 0

    shown = results[: args.limit]
    lines = [f"**{data.get('count')} résultats** pour « {args.query} » — les {len(shown)} meilleurs :", ""]
    for index, r in enumerate(shown, start=1):
        seeders = r.get("seeders")
        seed_txt = f"{seeders} seed" if isinstance(seeders, int) and seeders >= 0 else "seed ?"
        quality = r.get("quality") or ""
        lang = r.get("language") or ""
        extra = " ".join(x for x in (quality, lang) if x)
        lines.append(
            f"**{index}.** {r['title'][:78]}\n"
            f"    {seed_txt} · {human(r.get('size'))} · {r['source']} · {r['kind']}"
            + (f" · {extra}" if extra else "")
        )
    lines.append("")
    lines.append("Répondez par le numéro pour lancer le téléchargement, ou « aucun ».")

    os.makedirs(os.path.dirname(LAST), exist_ok=True)
    with open(LAST, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "query": args.query,
                "results": [
                    {"index": i, "result_id": r["result_id"], "title": r["title"],
                     "source": r["source"], "kind": r["kind"]}
                    for i, r in enumerate(shown, start=1)
                ],
            },
            fh,
            ensure_ascii=False,
        )
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
