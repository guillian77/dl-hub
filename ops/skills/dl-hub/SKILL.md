---
name: dl-hub
description: "Use when searching or grabbing media via dl-hub."
version: 0.1.0
author: J.A.R.V.I.S.
license: MIT
metadata:
  hermes:
    tags: [media, torrent, ddl, qbittorrent, jdownloader, api]
    related_skills: [media-automation, unraid-docker-template, github]
---

# dl-hub

Service de recherche et de téléchargement unifié (torrent + DDL), piloté par HTTP et
conçu pour être appelé par un agent. Dépôt : `guillian77/dl-hub` (public).

## When to Use

- L'utilisateur demande de chercher, choisir ou télécharger un film, une série, un
  fichier : passe par dl-hub plutôt que par un navigateur.
- Il faut diagnostiquer une source muette, forcer une maintenance, ou modifier le repo.

## Contrat d'API

Base : `http://<hôte>:8089`. Interface web sur `/ui`. Aucune authentification sauf maintenance.

Chemins canoniques sous **`/api`** ; les anciens chemins (sans préfixe) restent servis en
**alias dépréciés** — les deux répondent à l identique. Préférer `/api` dans le code neuf.

| Méthode | Chemin | Corps / paramètres |
|---|---|---|
| POST | `/api/search` | `{query, kind?, min_seeders?, max_size_gb?, lang?}` |
| POST | `/api/grab` | `{result_id}` ou `{url, target?}` |
| GET | `/api/history?limit=30` | — |
| GET | `/api/sources` | état par source : ok / degraded / error / disabled |
| GET | `/api/health` | versions, planificateur, compteurs |
| GET | `/api/readyz` | sonde de disponibilité (503 si dégradé) |
| POST | `/api/maintenance/run?job=all\|plugins\|liveness` | en-tête `Authorization: Bearer $MAINTENANCE_TOKEN` |
| GET | `/ui` | interface web de recherche (HTML) |

*Note : Les anciens chemins (ex: `/search`, `/grab`) restent disponibles en alias dépréciés.*

`/search` renvoie `{count, results[]}` avec `result_id`, `title`, `source`, `kind`
(`torrent` ou `ddl`), `size`, `seeders`, `url`, `info_hash`.

`/grab` renvoie `status` : `added`, `duplicate`, ou une erreur HTTP explicite.

## Pièges vérifiés

- **Session qBittorrent** : `/api/v2/search/*` exige de réutiliser le même cookie `SID`
  entre `start`, `status` et `results`. Sans cookie persistant, le job est introuvable
  (404) et `status` reste vide. Utiliser un client HTTP à session (httpx.Client).
- **`installPlugin` répond 200 même pour une URL morte** : toujours relire
  `/api/v2/search/plugins` après installation pour vérifier que le plugin existe.
- **`search/downloadTorrent` renvoie 200 sans rien ajouter** : comparer les hashes de
  `/api/v2/torrents/info` avant/après, avec un délai borné.
- **`torrents/delete` exige le hash COMPLET (40 car.)** : un hash tronqué renvoie 200
  sans rien supprimer.
- **Les domaines des sites DDL changent** : tester la vivacité avant d'écrire un
  parseur, jamais après. Voir la table du README du dépôt.
- **Piège : `dl-protect.link` et Turnstile** : le captcha Cloudflare Turnstile n'est pas contournable par API ou solveur (9kw/deathbycaptcha). Le seul chemin fiable est l'ouverture de l'URL source dans le navigateur du PC utilisateur, la résolution manuelle du captcha, puis le copier-coller du lien final dans JDownloader. Le DL échouera en `BLOCK_HOSTER` tant que ce lien n'est pas remplacé.

## Piloter depuis Discord (mode conversation)

Deux scripts font tout le travail ; ne réinvente pas la liste à la main.

1. `python3 /opt/data/scripts/dlhub_search.py "<demande>" [--kind torrent|ddl] [--min-seeders N]`
   → affiche une liste numérotée (titre, seeders, taille, source) et mémorise les
   `result_id` dans `/opt/data/cache/dl-hub-last.json`. Colle la sortie telle quelle.
2. L'utilisateur répond un numéro.
3. `python3 /opt/data/scripts/dlhub_grab.py <numéro>` → lance réellement le
   téléchargement et rapporte le `status` réel (`added`, `duplicate`, ou l'erreur).
   `--list` rappelle la dernière liste.

Ne jamais choisir à la place de l'utilisateur : la sélection lui appartient, le script
ne fait qu'exécuter son choix. Ne jamais annoncer un téléchargement sans avoir lancé
la commande et lu sa sortie.

Rappels : torrent → qBittorrent (dossier `/downloads`), DDL → `.crawljob` consommé par
JDownloader (dossier `/watch` côté dl-hub = `/jDownloader2/watch` côté JDownloader).
Les liens `dl-protect.link` exigent un captcha à résoudre à la main dans le LinkGrabber.

## Maintenir le dépôt

Le projet suit un protocole d'équipe strict (rôles PO / DEV / TESTEUR, une PR par lot,
revue indépendante fail-closed, preuve par exécution réelle) décrit dans `CONTRIBUTING.md`.
Avant toute modification : lire la spec `docs/SPEC.md` et l'issue concernée.
Le workflow GitHub Actions publie l'image sur `ghcr.io/guillian77/dl-hub`.
