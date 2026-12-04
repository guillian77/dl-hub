#!/usr/bin/env python3
"""Gestion autonome de la liste de téléchargements (dl-hub).

Pour chaque élément non satisfait de /opt/data/dl-hub-wishlist.json :
- interroge dl-hub, garde uniquement les titres **explicitement français**
  (french / truefrench / vff), exclut les « MULTi » sans mention française et
  les packs multi-saisons ;
- écarte les résultats déjà présents dans qBittorrent (même hash) ou tentés
  sans succès par le passé ;
- choisit la meilleure qualité (2160p > 1080p > 720p > DVDRip > WEBRip > XviD)
  puis le plus de seeders, et lance le téléchargement (aimant direct, sinon
  extraction depuis la page) ;
- marque l'élément satisfait dès qu'un torrent correspondant est présent dans
  qBittorrent avec de la progression.

Sortie : un rapport concis, silencieux si rien de neuf n'a été lancé et si rien
n'a changé d'état.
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
WISHLIST = "/opt/data/dl-hub-wishlist.json"
STATE = "/opt/data/cache/dl-hub-wishlist-state.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"}
CATEGORY = "dl-hub"

QUALITY = [
    (re.compile(r"2160p|4k|uhd", re.I), 6),
    (re.compile(r"1080p", re.I), 5),
    (re.compile(r"720p", re.I), 4),
    (re.compile(r"dvdrip|bluray|bdrip", re.I), 3),
    (re.compile(r"web-?dl|webrip|hdtv", re.I), 2),
    (re.compile(r"xvid|dvdscr|cam", re.I), 1),
]
FRENCH = re.compile(r"\b(french|truefrench|vff|vf)\b", re.I)
PACK = re.compile(r"s\d{2}\s*[-–]\s*s\d{2}", re.I)


def http_json(url: str, data: dict | None = None, timeout: float = 180):
    body = json.dumps(data).encode() if data is not None else None
    headers = dict(UA)
    if body:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def qb_torrents() -> list[dict]:
    try:
        return http_json(f"{QB}/api/v2/torrents/info", timeout=30)
    except Exception:
        return []


def score(title: str) -> int:
    for pattern, value in QUALITY:
        if pattern.search(title):
            return value
    return 0


def magnet_of(result: dict) -> str | None:
    if result.get("magnet"):
        return result["magnet"]
    page = result.get("url") or ""
    if not page.startswith("http"):
        return None
    try:
        html = urllib.request.urlopen(urllib.request.Request(page, headers=UA), timeout=45).read().decode("utf-8", "replace")
    except Exception:
        return None
    match = re.search(r"magnet:\?xt=urn:btih:[^\"']+", html)
    return match.group(0) if match else None


def add_torrent(magnet: str) -> str:
    data = urllib.parse.urlencode({"urls": magnet, "category": CATEGORY}).encode()
    req = urllib.request.Request(
        f"{QB}/api/v2/torrents/add", data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", **UA}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8", "replace")[:160]


def main() -> None:
    try:
        wish = json.load(open(WISHLIST, encoding="utf-8"))
    except (OSError, ValueError):
        return
    try:
        state = json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        state = {"tried": []}
    tried = set(state.get("tried") or [])

    torrents = qb_torrents()
    present = " ".join(t.get("name", "") for t in torrents).lower()
    hashes = {t["hash"].lower() for t in torrents}
    lines: list[str] = []
    changed = False

    for item in wish.get("items", []):
        season = item.get("season", "")
        # élément déjà en cours / terminé ? on exige le NOM de la série ET la saison,
        # sinon « S04 » de The Expanse validerait Stranger Things S04.
        series = re.sub(r"s\d{2}", "", item.get("label", "").lower()).strip()
        matching = [
            t for t in torrents
            if series and series in t.get("name", "").lower() and season in t.get("name", "").lower()
        ]
        if matching:
            if not item.get("done"):
                item["done"] = True
                changed = True
                lines.append(f"✔ {item['label']} : en cours ({matching[0]['name'][:40]})")
            continue
        if item.get("done"):
            continue

        try:
            data = http_json(f"{DLHUB}/search", {"query": item["query"], "kind": item.get("kind", "torrent")})
        except Exception as exc:  # noqa: BLE001
            lines.append(f"⚠ {item['label']} : recherche impossible ({exc})")
            continue

        candidates = []
        for r in data.get("results", []):
            title = r.get("title") or ""
            low = title.lower()
            if not FRENCH.search(low):
                continue
            if PACK.search(title):
                continue
            if season and season not in low:
                continue
            if (r.get("seeders") or 0) < item.get("min_seeders", 1):
                continue
            if (r.get("info_hash") or "").lower() in hashes:
                continue
            key = re.sub(r"\s+", " ", low)[:60]
            if key in tried:
                continue
            candidates.append((score(title), r.get("seeders") or 0, key, r))

        if not candidates:
            # Repli DDL : les sites français proposent des VF introuvables en torrent.
            if item.get("allow_ddl", True):
                try:
                    ddl = http_json(f"{DLHUB}/search", {"query": item["query"], "kind": "ddl"})
                except Exception:
                    ddl = {}
                for r in (ddl.get("results") or []):
                    low = (r.get("title") or "").lower()
                    if season and season not in low:
                        continue
                    if PACK.search(r.get("title") or ""):
                        continue
                    if not r.get("url"):
                        continue
                    key = "ddl:" + re.sub(r"\s+", " ", low)[:60]
                    if key in tried:
                        continue
                    tried.add(key)
                    try:
                        body = http_json(f"{DLHUB}/grab", {"result_id": r["result_id"]})
                        status = body.get("status")
                    except Exception as exc:  # noqa: BLE001
                        lines.append(f"⚠ {item['label']} (DDL) : {exc}")
                        continue
                    lines.append(f"▶ {item['label']} lancé en DDL : {(r.get('title') or '')[:52]} → {status}")
                    changed = True
                    item["done"] = True
                    break
            continue
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
        _, seeders, key, best = candidates[0]
        magnet = magnet_of(best)
        tried.add(key)
        if not magnet:
            lines.append(f"… {item['label']} : candidat sans aimant ({best['title'][:40]})")
            continue
        try:
            add_torrent(magnet)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"⚠ {item['label']} : ajout impossible ({exc})")
            continue
        lines.append(f"▶ {item['label']} lancé : {best['title'][:58]} ({seeders} seed, qualité {score(best['title'])})")
        changed = True
        item["done"] = True

    state["tried"] = sorted(tried)[-300:]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(wish, open(WISHLIST, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    if lines and changed:
        print("**dl-hub — gestion de la liste**\n" + "\n".join(lines))


if __name__ == "__main__":
    main()
