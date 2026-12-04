# dl-hub

Service d'automatisation de recherche et de téléchargement (torrent + DDL) pour un
homelab Unraid, piloté depuis un agent Discord.

- Recherche unifiée : plugins qBittorrent, indexeurs Prowlarr, parseurs DDL
  maison et deux sites torrent français (`cpasbien`, `oxtorrent`).
- Routage automatique : aimant/.torrent → qBittorrent, lien direct → JDownloader.
- Historique SQLite anti-doublon, mise à jour automatique des sources.

La spécification fonctionnelle vit dans [`docs/SPEC.md`](docs/SPEC.md).
Le protocole de l'équipe de développement est dans [`CONTRIBUTING.md`](CONTRIBUTING.md).
Le contrat HTTP complet est dans [`docs/API.md`](docs/API.md).
Les agents (Claude Code, Codex, Hermes…) commencent par [`AGENTS.md`](AGENTS.md) :
prérequis, commandes exactes, conventions et pièges vérifiés.

## État

Lot 1 (socle torrent) : recherche qBittorrent + Prowlarr, routeur torrent,
historique SQLite et API HTTP.

Lot 2 (volet DDL) : trois parseurs de sites DDL français, routage vers
JDownloader par fichier `.crawljob`, anti-doublon sur l'URL normalisée.
Les sites sont choisis par un test de vivacité réel ; leurs domaines changent
souvent, voir la section [Sources DDL](#sources-ddl).

Lot 3 (maintenance automatique) : mise à jour des plugins qBittorrent par
`installPlugin`, sonde de vivacité périodique de toutes les sources, et
planificateur interne asynchrone (aucun cron externe, aucune alerte sortante).
Voir [Maintenance automatique](#maintenance-automatique).

## Sources DDL

Sélection faite le 4 décembre 2026 par requêtes HTTP réelles (User-Agent
navigateur, sans navigateur headless). Critères : réponse 200, formulaire de
recherche GET/POST simple, résultats présents dans le HTML, aucun mur
JavaScript ni challenge anti-bot.

| Site | Domaines essayés | Code HTTP constaté | Décision |
|---|---|---|---|
| Zone-Téléchargement | `.ws`, `.rest`, `.net`, `.show` | `000` (DNS/TLS) | écartés |
| Zone-Téléchargement | `.meme` | `200` → redirige `.design` | écarté (redirection) |
| Zone-Téléchargement | `.design`, `.cheap`, `.estate`, `.fitness`, `.rentals` | `200` | **retenu : `.design`** |
| Extreme-Download | `.cx`, `.lol`, `.vet` | `000` | écartés |
| Extreme-Download | `.top` | `200` page, recherche `403` Cloudflare « Just a moment… » | écarté (anti-bot) |
| Extreme-Download | `.ws` | `200` mais redirection JavaScript `/lander` | écarté (mur JS) |
| Extreme-Download | `.al` | `200`, site de streaming sans lien DDL | écarté (pas du DDL) |
| Extreme-Download | `.design`, `.cheap`, `.estate`, `.fitness`, `.rentals` | `200` | **retenu : `.design`** |
| Annuaire-Téléchargement | `.bid`, `.moe`, `.day`, `.life` | `000` | écartés |
| Annuaire-Téléchargement | `.cfd`, `.click` | `200` mais domaine parqué (`ww17.…`, aucun titre) | écartés |
| Annuaire-Téléchargement | `.design`, `.cheap`, `.estate`, `.fitness`, `.rentals` | `200` | **retenu : `.design`** |
| Wawacity | `.best`, `.lol`, `.vip`, `.one`, `.city` | `000` | écartés |
| Wawacity | `.ec` | `200`, autre site de streaming anglophone | écarté |
| Wawacity | `.design` (via `.cfd`, `.cheap`, `.rentals`) | `200`, recherche `?p=films&search=` fonctionnelle (`?p=recherche&q=` ne filtre rien) | **retenu : `.design`** |
| Tirexo | `tirexo.com` | `410` → `hydracker.ws` | écarté (devenu tracker torrent) |
| Hydracker | `.ws` | `200`, recherche POST `torrentSearch` | écarté (torrent, pas DDL) |
| ZT-ZA | `zone-annuaire.design` | `200`, recherche `?p=films\|series&search=` | **retenu : `.design`** (clone du backend ZT, liens `dl-protect`) |

Parseurs livrés (un fichier par site, interface commune `DdlSource`) :

- `zone_telechargement` — `GET /?p=films&search=<q>`, blocs `div.cover_global`.
- `extreme_down` — même recherche, liens `a.top-last.thumbnails`.
- `annuaire_telechargement` — même recherche, cartes `div.statcard-fiche`.
- `wawacity` — même recherche, cartes `div.wa-sub-block.wa-post-detail-item`.
- `zone_annuaire` — même recherche, tableaux de couvertures `img.aff1` (titre,
  qualité, langue et taille dans l'attribut `onmouseover`).

Wawacity et Zone-Annuaire renvoient les dix derniers ajouts quand une section
n'a aucun résultat : le parseur filtre par titre pour ne pas remonter
« Rocketman » sur une recherche « dexter ». Leurs fiches passent par
`dl-protect.link` comme Zone-Téléchargement ; le lien extrait est donc réel
mais reste soumis au captcha Turnstile de dl-protect, non contournable ici.

Chaque parseur extrait `title`, l'URL de la fiche, `quality` et la langue quand
elle est dans la liste. Pour les six premiers résultats, la fiche est lue en
parallèle (bornée) pour extraire le premier lien `dl-protect.link` réel (les
liens premium `rqts-url` sont ignorés), la taille (`700 Mo` → octets) et la
langue. `url` ne porte qu'un lien de téléchargement réel ; `page_url` la fiche
d'origine. Un résultat non enrichi garde `url` vide et `/api/grab` le refuse en
`422` (aucun `.crawljob` écrit), plutôt que d'envoyer la page HTML à
JDownloader. Un parseur qui échoue est isolé : les autres sources répondent
quand même et `/api/sources` le montre en `status: "error"`.

## Sources torrent scrapées

Deux sites torrent français sont interrogés directement, sans plugin
qBittorrent ni navigateur headless. Tous deux exposent un **info-hash** ou un
aimant utilisable par qBittorrent : aucun captcha, aucune page intermédiaire.

| Source | Recherche | Catégories | Résultats | Aimant |
|---|---|---|---|---|
| `cpasbien` | `POST /` corps `torrentSearch=<q>` (302 vers `/recherche/<q>`) ; catégorie : `GET /recherche/<cat>/<q>` | `/category/series`, `films`, `musique`, `jeux-pc`, `ebooks` (slug repris dans `/recherche/<slug>/<q>`) | `a.titre[href^="/detail/"]`, taille `div.poid`, seeds `span.seed_ok`, leechs `div.down` | fiche : info-hash hex dans `href="/get_torrents/<40 hex>"`, aimant reconstruit |
| `oxtorrent` | `GET /recherche/<q>` (`+` entre les mots) | préfixe `/recherche/{1080p,720p,films,series,films-french,films-vostfr}/<q>` | `a[href^="/torrent/"]`, colonnes taille/seeds/leechs | fiche : aimant complet (info-hash base32 + trackers) |

Le champ `category` de `POST /api/search` choisit la catégorie quand la source
la connaît ; une valeur inconnue est ignorée et la recherche reste générale.
Le parseur ne lit que les six premières fiches, séquentiellement, pour
récupérer l'info-hash ; les résultats suivants restent utilisables avec leur
page. cpasbien répond `429` quand les requêtes s'enchaînent : les appels sont
espacés d'une seconde et un `429` devient `status: "error"` avec un message
lisible, sans jamais faire échouer `/api/search`. Chaque source se coupe avec
`CPASBIEN_ENABLED=0` ou `OXTORRENT_ENABLED=0`.


## Maintenance automatique

Trois passes tournent dans le processus de dl-hub, sans cron externe et sans
aucune notification sortante : dl-hub **expose** un état, un cron Hermes (ou
n'importe quel superviseur) le lit et décide d'alerter.

### 1. Mise à jour des plugins qBittorrent

qBittorrent ne met à jour que **ses** plugins ; un plugin tiers reste figé.
Le seul mécanisme est `POST /api/v2/search/installPlugin` avec le paramètre de
formulaire `sources` (une URL de fichier `.py`, plusieurs séparées par des
virgules) — c'est le contrat utilisé par `QbitClient.install_plugin_sources`.

La passe (`PLUGIN_SOURCES`, `PLUGIN_REFRESH_INTERVAL_HOURS`) :

1. télécharge chaque fichier `.py` et lit son en-tête `# VERSION:` ;
2. ne réinstalle **que** si la version distante diffère de la version
   installée (ou si le plugin est absent) ;
3. relit `GET /api/v2/search/plugins` jusqu'à voir la version attendue et ne
   déclare un succès que sur cette preuve.

Deux pièges vérifiés sur qBittorrent 5.3.1 / WebAPI 2.16.2 :

- `installPlugin` répond **HTTP 200 même quand rien n'est installé** (URL
  morte, fichier invalide). Le code HTTP ne prouve rien : seule la relecture de
  la liste des plugins fait foi, d'où le statut `failed` explicite ;
- la version affichée est normalisée (`# VERSION: 1.0` devient `1`). La
  comparaison est donc tolérante (`1.0` == `1`), sinon chaque passe
  réinstallerait le plugin en croyant à une mise à jour.

Le rapport de passe (`installed` / `updated` / `unchanged` / `failed`, plus le
détail par URL) est renvoyé par `POST /api/maintenance/run?job=plugins` et conservé
dans `/api/health`.

### 2. Vivacité des sources

Chaque source répond à une sonde légère, bornée par `PROBE_TIMEOUT`
(`LIVENESS_INTERVAL_HOURS`) et lancée sur une **requête de référence**
`LIVENESS_QUERY` (un terme qui existe forcément sur ces sites, `matrix` par
défaut) :

| Source | Sonde | Coût |
|---|---|---|
| `qbit_plugins` | `GET /api/v2/search/plugins` | 1 appel, pas de recherche |
| `prowlarr` | `GET /api/v1/system/status` puis `/api/v1/health` | 2 appels |
| chaque parseur DDL | `GET` de la page de recherche + parsing, **sans** lire de fiche | 1 requête |
| `cpasbien` / `oxtorrent` | `POST`/`GET` de la page de recherche + parsing, **sans** lire de fiche | 1 requête |

Trois verdicts, jamais confondus :

- `ok` : la source sert (réponse + au moins `LIVENESS_MIN_RESULTS` résultat(s)
  sur la requête de référence pour un site DDL, au moins un plugin actif pour
  qBittorrent) ;
- `degraded` : la source **répond** mais ne rend rien d'exploitable —
  recherche à 0 résultat, 403 Cloudflare, plugin installé mais désactivé,
  alertes Prowlarr. C'est le cas « le site est vivant, le parseur est cassé » ;
- `error` : injoignable (DNS, TLS, délai dépassé, connexion refusée).

`GET /api/sources` expose pour chaque source `status`, `last_error` (message court,
y compris pour `degraded`), `last_checked` (ISO 8601 UTC), `last_latency_ms` et
`last_result_count` (résultats de la dernière recherche ; ceux de la recherche
de référence pour les sources qui en font une). Une
recherche de référence muette — moins de `LIVENESS_MIN_RESULTS` résultats —
passe la source en `degraded` avec un message explicite : un parseur cassé ne
peut plus rester `ok` à 0 résultat. Une source non configurée reste `disabled`
et n'émet aucune requête.

### 3. Planificateur interne

`MaintenanceScheduler` (`app/maintenance/scheduler.py`) démarre une tâche
asyncio par passe au démarrage de l'application et l'arrête avec elle :

- intervalles configurables, en heures (`PLUGIN_REFRESH_INTERVAL_HOURS`,
  défaut 12 h ; `LIVENESS_INTERVAL_HOURS`, défaut 24 h) ;
- l'exécution bloquante (HTTP) est déportée dans un thread, la boucle
  asyncio n'est jamais bloquée ;
- deux passes d'un même travail ne se chevauchent jamais : le verrou est non
  bloquant et la seconde est comptée `skipped: 1` ;
- une exception dans une passe est enregistrée (`last_status: "error"`,
  `last_error`) et **ne tue pas la boucle** ;
- `stop()` réveille les boucles, borne l'attente et annule ce qui reste :
  l'arrêt de l'application ne laisse pas de tâche orpheline.

`GET /api/health` expose `maintenance.jobs.<job>.last_run` et `next_run` (ISO 8601
UTC), plus `last_status`, `last_duration_ms`, `runs`, `failures`, `skipped` et
le dernier rapport. `MAINTENANCE_ENABLED=0` coupe tout (les endpoints répondent
alors `503`).

### Déclenchement manuel protégé

`POST /api/maintenance/run` lance une passe immédiatement (diagnostic, cron
externe). Il est protégé par un jeton partagé :

- `MAINTENANCE_TOKEN` renseigné → en-tête obligatoire
  `Authorization: Bearer <jeton>` ; sans lui ou avec un mauvais jeton, réponse
  `401` (`WWW-Authenticate: Bearer`) ;
- `MAINTENANCE_TOKEN` vide (défaut) → **l'endpoint n'existe pas** : `404`.
  Aucun déclencheur n'est ouvert par défaut sur une application qui écoute
  `0.0.0.0`. Définir un jeton est donc obligatoire pour utiliser le cron.

`GET /api/health` et `GET /api/sources` restent **publics** : ils ne font que lire un
état déjà calculé, sans lancer d'action ni toucher qBittorrent.

`GET /api/health` répond **toujours** `200` (rapport complet dans le corps :
`status`, `sources`, `maintenance`). La sonde de disponibilité utilisée par le
HEALTHCHECK est `GET /api/readyz` : `200` quand tout est prêt, `503` dès qu'une
source configurée est en `error`/`degraded` ou que `/watch` n'est pas un vrai
point de montage. Son corps porte un tableau `problems` qui nomme la cause.
Une source configurée mais jamais sondée (`unknown`) ne bloque pas : le premier
démarrage reste possible.

### Ce qui reste manuel

- **La liste des plugins** : `PLUGIN_SOURCES` est une liste d'URL de fichiers
  `.py` précises (dépôt officiel `qbittorrent/search-plugins` + dépôts
  communautaires vivants). Un dépôt qui renomme ou supprime un fichier doit
  être corrigé à la main ; le rapport le signale en `failed`.
- **La configuration des plugins** : installer n'est pas configurer. Le plugin
  Jackett, par exemple, reste inutilisable tant que son URL et sa clé d'API ne
  sont pas renseignées dans qBittorrent.
- **Les domaines des sites DDL** : la sonde détecte un site mort ou une
  recherche cassée (`degraded`), elle ne répare pas le parseur ; le domaine et
  les sélecteurs se mettent à jour à la main.
- **Le montage `JD_WATCH_DIR` et le FolderWatch JDownloader** (voir plus bas).
- **L'alerte** : dl-hub ne poste rien sur Discord. Un cron Hermes lit
  `/api/health` et décide de la notification.

## Prérequis qBittorrent

Le grab d'un résultat de plugin (source `qbit_plugins`) s'appuie sur
`POST /api/v2/search/downloadTorrent`, introduit par la **WebAPI 2.11**
(**qBittorrent 5.0**). Il faut donc **qBittorrent 5.0+ / WebAPI 2.11+**
(vérifié sur 5.3.1 / WebAPI 2.16.2).

Sur **qBittorrent 4.6** (WebAPI 2.9), cet endpoint n'existe pas : la recherche
reste entièrement utilisable, mais le grab d'un résultat de plugin échoue
explicitement (HTTP 502, `search/downloadTorrent: HTTP 404`) sans écrire de
ligne d'historique. Les aimants et fichiers `.torrent` (Prowlarr) ne sont pas
concernés : ils passent par `/api/v2/torrents/add`, disponible de longue date.

Après l'ajout, dl-hub applique `QBIT_CATEGORY` via `torrents/setCategory` (la
catégorie est créée si elle n'existe pas encore) et `QBIT_SAVEPATH` via
`torrents/setLocation`, puis relit les deux valeurs dans `/torrents/info`
avant de répondre. Un grab n'est jamais rapporté comme réussi si le torrent
n'apparaît pas : l'attente est bornée par `QBIT_GRAB_TIMEOUT` (15 s par défaut).

## Configuration

Tout vient de l'environnement, aucun identifiant n'est stocké dans le code.

| Variable | Rôle | Défaut |
|---|---|---|
| `QBIT_URL` | URL de l'API web qBittorrent, ex. `http://192.168.1.10:8080` | vide (source désactivée) |
| `QBIT_USER` | Identifiant qBittorrent | vide |
| `QBIT_PASS` | Mot de passe qBittorrent | vide |
| `PROWLARR_URL` | URL de Prowlarr, ex. `http://192.168.1.10:9696` | vide (source désactivée) |
| `PROWLARR_API_KEY` | Clé d'API Prowlarr (alias accepté : `PROWLARR_KEY`) | vide |
| `DLHUB_DB_PATH` | Chemin de la base SQLite (alias accepté : `DLHUB_DB`) | `dlhub.db` |
| `QBIT_SAVEPATH` | Dossier d'enregistrement passé à qBittorrent | vide (défaut qBittorrent) |
| `QBIT_CATEGORY` | Catégorie qBittorrent appliquée aux ajouts | `dl-hub` |
| `QBIT_GRAB_TIMEOUT` | Attente max. (s) de l'apparition d'un torrent après un grab plugin | `15` |
| `JD_WATCH_DIR` | Dossier surveillé par JDownloader (FolderWatch) ; vide = envoi DDL désactivé | vide |
| `JD_WATCH_STRICT` | `1` = refuser de démarrer si `JD_WATCH_DIR` n'est pas un vrai point de montage ; `0` = avertir et passer `/api/readyz` en `503` | `0` |
| `JD_CONSUME_TIMEOUT` | Attente max. (s) de la disparition d'un `.crawljob` | `60` |
| `DDL_ENABLED` | Active (`1`) ou coupe (`0`) les trois parseurs DDL | `1` |
| `CPASBIEN_ENABLED` | Active (`1`) ou coupe (`0`) la source torrent cpasbien | `1` |
| `OXTORRENT_ENABLED` | Active (`1`) ou coupe (`0`) la source torrent oxtorrent | `1` |
| `MAINTENANCE_ENABLED` | Active (`1`) ou coupe (`0`) le planificateur interne | `1` |
| `MAINTENANCE_TOKEN` | Jeton exigé (`Authorization: Bearer`) sur `POST /api/maintenance/run` ; vide = endpoint désactivé (`404`) | vide |
| `PLUGIN_SOURCES` | URL de fichiers `.py` de plugins, séparées par des virgules | dépôt officiel + dépôt communautaire (voir `app/config.py`) |
| `PLUGIN_REFRESH_INTERVAL_HOURS` | Intervalle de la passe de mise à jour des plugins (heures) | `12` |
| `LIVENESS_INTERVAL_HOURS` | Intervalle de la passe de vivacité (heures) | `24` |
| `LIVENESS_QUERY` | Requête de référence des sondes (un terme qui existe forcément) | `matrix` |
| `LIVENESS_MIN_RESULTS` | Résultats minimaux attendus sur la requête de référence ; en dessous, la source passe `degraded` | `1` |
| `PROBE_TIMEOUT` | Délai max. (s) d'une sonde et d'un téléchargement de plugin | `10` |
| `PORT` | Port d'écoute HTTP | `8089` |
| `HOST` | Adresse d'écoute HTTP | `0.0.0.0` |

## Installation en conteneur

Procédure complète : [`docs/INSTALL.md`](docs/INSTALL.md). Résumé Unraid :

1. récupérer l'image : le dépôt et le paquet GHCR sont **publics**, donc
   `docker pull ghcr.io/guillian77/dl-hub:latest` fonctionne sans identifiants ;
   ou la construire :
   `docker build -t ghcr.io/guillian77/dl-hub:latest .` ;
2. installer le template :
   `wget -O /boot/config/plugins/dockerMan/templates-user/dl-hub.xml https://raw.githubusercontent.com/guillian77/dl-hub/master/templates/dl-hub.xml`
   puis **Docker → Add Container → dl-hub** ;
3. monter `/mnt/user/appdata/dl-hub` sur `/data` (base SQLite) et le dossier
   FolderWatch de JDownloader sur `/watch` en lecture-écriture ;
4. renseigner `QBIT_*`, `PROWLARR_*` et `MAINTENANCE_TOKEN`, puis vérifier
   `curl -s http://<unraid>:8089/api/health`.

Côté JDownloader, la fonction **FolderWatch** doit être activée et pointer sur
le même dossier hôte que le montage `/watch` ; dl-hub y dépose les
`.crawljob` (voir [Routage DDL](#routage-ddl-et-limites-connues)).

Hors Unraid, `docker-compose.yml` sert de référence :

```bash
printf 'QBIT_URL=http://192.168.1.10:8080\nQBIT_USER=admin\nQBIT_PASS=secret\nJD_WATCH_DIR_HOST=/srv/jdownloader/watch\n' > .env
docker compose up -d --build
curl -s http://localhost:8089/api/health
```

**Limites de cette livraison** : l'image n'a **pas** été construite ni lancée
ici, faute de démon Docker dans l'environnement de développement. Le Dockerfile,
le template et le compose sont vérifiés statiquement par
`tests/test_lot4_config.py`, et l'application a été démarrée en local avec les
variables exactes du template (`/api/health` répond `200`), mais `docker build`,
l'UID réel du PID 1 dans le conteneur (`cat /proc/1/status`, pas
`docker exec ... id` qui s'exécute en root), le HEALTHCHECK Docker et
le déploiement Unraid restent à valider au premier démarrage réel. Le détail
est dans [`docs/INSTALL.md`](docs/INSTALL.md#9-limites-connues).

## Lancement local

```bash
python3.11 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

export QBIT_URL=http://127.0.0.1:8080 QBIT_USER=admin QBIT_PASS=...
export PROWLARR_URL=http://127.0.0.1:9696 PROWLARR_API_KEY=...
export DLHUB_DB_PATH=./dlhub.db
export JD_WATCH_DIR=/chemin/vers/jdownloader/watch
export PORT=8089

python -m app.main
```

`python -m app.main` lance uvicorn en honorant `PORT` et `HOST`. Le lancement
`uvicorn app.main:app --host 0.0.0.0 --port 8089` reste possible, mais le port y
est alors codé en dur et `PORT` est ignoré.

## Interface web

Une interface de recherche et de sélection est servie par le même processus,
**sous le préfixe `/ui`**, sans build front ni dépendance JavaScript externe.
Elle consomme les mêmes fonctions internes que l'API, dont les routes
canoniques sont sous `/api` : `/ui` et `/api/search` sont deux surfaces
distinctes du même service.

| Page | Rôle |
| --- | --- |
| `GET /ui` | formulaire de recherche (titre, type torrent/DDL, seeders min., langue) |
| `GET /ui/search?q=...` | résultats : titre, seeders, taille (Go/Mo), source, page d'origine, qualité, langue, bouton « Prendre » |
| `POST /ui/grab` | envoi d'un résultat, statut réel (`added`, `duplicate`, erreur) renvoyé par `/api/grab` |
| `GET /ui/history` | 30 derniers téléchargements avec statut |
| `GET /ui/sources` | état des sources (`ok`, `degraded`, `error`, `disabled`), dernière vérification, latence |

Un résultat sans lien de téléchargement réel (fiche DDL sans lien dl-protect,
torrent sans aimant ni `.torrent`) est affiché avec un bouton **désactivé** et
l'explication ; aucun envoi n'est tenté. La colonne **Page** pointe vers la
fiche d'origine (`page_url`, sinon `url` quand c'est une page http(s)) et
affiche le moteur ou la source à côté ; aucun lien n'est produit pour un aimant
ni pour un téléchargement direct sans fiche. Les liens s'ouvrent dans un
nouvel onglet (`rel="noopener noreferrer"`) et sont échappés par le gabarit.
Le clic « Prendre » met à jour la
ligne sans recharger la page quand JavaScript est disponible ; sinon le
formulaire classique renvoie une page de résultat.

**Sécurité** : aucune authentification en v1. L'interface ne montre aucun
secret et n'expose que des données déjà publiques côté sources. Elle est
destinée au **réseau local uniquement** : ne pas publier le port du service
(`8089` par défaut) sur Internet, ni via une redirection de box, ni via un
reverse proxy ouvert. Si un accès distant est nécessaire, passer par le VPN du
foyer plutôt que d'exposer l'interface.

## API

Toutes les routes JSON sont **canoniques sous `/api`**. Les anciens chemins
sans préfixe restent servis en **alias dépréciés** (`deprecated` dans
l'OpenAPI) avec exactement la même réponse : même code HTTP, même
`Content-Type`, même corps. Ils seront supprimés dans une version ultérieure ;
tout nouveau client doit viser `/api`.

| Méthode | Route canonique | Alias déprécié | Rôle |
|---|---|---|---|
| `POST` | `/api/search` | `/search` | recherche unifiée |
| `POST` | `/api/grab` | `/grab` | envoi vers qBittorrent ou JDownloader |
| `GET` | `/api/history` | `/history` | derniers envois |
| `GET` | `/api/sources` | `/sources` | état des sources |
| `GET` | `/api/health` | `/health` | état complet (toujours 200) |
| `GET` | `/api/readyz` | `/readyz` | sonde de disponibilité (503 si non prêt) |
| `POST` | `/api/maintenance/run` | `/maintenance/run` | passe de maintenance (jeton) |

Le contrat détaillé et les exemples de réponse sont dans [`docs/API.md`](docs/API.md).

```bash
# Recherche fusionnée et dédoublonnée
curl -s -X POST http://localhost:8089/api/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"andor","min_seeders":10,"max_size_gb":20,"lang":"fr"}'

# Envoi d'un résultat dans qBittorrent (result_id issu de /api/search)
curl -s -X POST http://localhost:8089/api/grab \
  -H 'Content-Type: application/json' \
  -d '{"result_id":"<result_id>"}'

# Envoi d'un lien DDL direct : aucun result_id, routage JDownloader
curl -s -X POST http://localhost:8089/api/grab \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://dl-protect.link/xxxx?fn=..."}'

# Recherche restreinte au DDL
curl -s -X POST http://localhost:8089/api/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"matrix","kind":"ddl"}'

# Historique (30 derniers par défaut, plus récent d'abord)
curl -s 'http://localhost:8089/api/history?limit=30'

# Santé et état des sources
curl -s http://localhost:8089/api/health
curl -s http://localhost:8089/api/sources

# Maintenance : lancer une passe immédiatement (liveness | plugins | all)
# Exige MAINTENANCE_TOKEN configuré et l'en-tête Authorization: Bearer.
curl -s -X POST -H "Authorization: Bearer $MAINTENANCE_TOKEN" \
  'http://localhost:8089/api/maintenance/run?job=liveness'
curl -s -X POST -H "Authorization: Bearer $MAINTENANCE_TOKEN" \
  'http://localhost:8089/api/maintenance/run?job=plugins'
curl -s -X POST -H "Authorization: Bearer $MAINTENANCE_TOKEN" \
  'http://localhost:8089/api/maintenance/run?job=all'
```

`/api/health` porte aussi un bloc `maintenance` avec `last_run` et `next_run` de
chaque passe. Une passe déjà en cours n'est jamais doublée : la réponse de
`/api/maintenance/run` porte alors `status: "busy"`. Avec
`MAINTENANCE_ENABLED=0`, `/api/maintenance/run` répond `503` et `/api/health` renvoie
`{"enabled": false}`.

Une source en erreur n'interrompt jamais la recherche : les résultats des autres
sources sont renvoyés avec HTTP 200, et l'échec apparaît dans `/api/health` et
`/api/sources` (`status: "error"`, `last_error`).

## Routage DDL et limites connues

Un `POST /api/grab` avec `{"url": "..."}` n'a besoin d'aucune recherche : l'URL est
normalisée (hôte/schéma en minuscules, paramètres de traçage retirés, fragment
supprimé, paramètres restants triés), puis écrite dans un `.crawljob`. Une URL
de fiche de site DDL (domaine `zone-telechargement`/`extreme-down`/
`annuaire-telechargement`) est refusée en HTTP 422 : ce n'est pas un lien de
téléchargement, rien n'est écrit.

```
text=<url>
packageName=<titre>
autoStart=TRUE
comment=dl-hub <id>
```

L'écriture est atomique (fichier temporaire dans le même dossier puis
`os.replace`) et le fichier final est en `0644` pour rester lisible par un
JDownloader tournant sous un autre UID. Le nom est horodaté avec un suffixe
aléatoire. Si `JD_WATCH_DIR` est vide ou n'existe pas, l'envoi est refusé
explicitement (HTTP 400). Après écriture, le service attend la disparition du
fichier pendant `JD_CONSUME_TIMEOUT` ; s'il est toujours là, l'API renvoie
HTTP 502 et l'historique porte `status: "failed"` pour cet envoi. Un second
envoi de la même URL après un succès (casse, `utm_*`, `fbclid`, fragment)
renvoie `status: "duplicate"` avec la date du premier envoi, sans créer de
second fichier. Un envoi `failed` n'est pas un doublon : un nouvel essai
réécrit un `.crawljob` et remplace la ligne d'historique.

**Limite de vérification (honnête)** : le conteneur de développement de dl-hub
ne voit pas `/mnt/user`, donc la consommation réelle par un JDownloader en
production n'a pas pu être observée. Les tests et la vérification de bout en
bout utilisent un dossier temporaire local et un consommateur simulé qui copie
puis supprime les `.crawljob`. Restent à vérifier côté déploiement : montage
effectif de `JD_WATCH_DIR` dans le conteneur, activation du FolderWatch dans
JDownloader, et apparition du paquet dans JDownloader. Les liens extraits sont
des liens `dl-protect.link` : JDownloader doit avoir le plugin correspondant
(et la résolution peut demander un captcha, comme dans un navigateur). Les
domaines DDL changent souvent ; un parseur cassé est isolé, signalé `degraded`
par la sonde de vivacité (voir [Maintenance automatique](#maintenance-automatique))
mais doit être corrigé manuellement.

## Tests

```bash
python -m pytest -q
```

Les tests d'intégration démarrent de faux serveurs HTTP locaux (aucun accès
réseau externe). Les tests e2e réels sont sautés automatiquement si `QBIT_URL`
ou `PROWLARR_URL` ne sont pas définis. Les parseurs DDL sont testés hors réseau
sur des pages HTML réelles figées dans `tests/fixtures/ddl/` ; le test de
vivacité réel se lance avec `DLHUB_LIVE_TESTS=1 python -m pytest tests/test_lot2.py -q`.

`tests/test_lot3.py` couvre la maintenance sans réseau : faux qBittorrent
(`/search/plugins`, `/installPlugin`), faux Prowlarr, sources DDL simulées et
téléchargement de plugins injecté. Y sont vérifiés les trois pièges du lot :
`installPlugin` qui répond 200 sans rien installer, la version normalisée
(`1.0` → `1`), et la distinction `degraded` / `error` d'un site DDL.
