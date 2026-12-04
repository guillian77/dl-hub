# API HTTP de dl-hub

Référence du contrat exposé par `app/main.py`. Tout ce qui est écrit ici est
vérifié sur le code de `master` ; les exemples de réponse sont des réponses
réelles capturées en local (sources désactivées ou faux upstream), pas des
reconstitutions.

- Base : `http://<hôte>:8089` (`PORT`, défaut `8089`).
- **Routes canoniques sous `/api`** ; l'interface web vit sous `/ui`.
- Les anciens chemins sans préfixe restent servis en **alias dépréciés** : même
  requête, même code HTTP, même `Content-Type`, même corps JSON. Ils sont
  marqués `deprecated` dans l'OpenAPI (`/openapi.json`) et seront supprimés
  dans une version ultérieure ; tout nouveau client doit viser `/api`.
- Corps et réponses en JSON UTF-8. Envoyer `Content-Type: application/json`.
- **Pas d'authentification globale.** Seule `POST /api/maintenance/run` est
  protégée par un jeton partagé (voir plus bas).
- Erreur applicative : corps `{"detail": "message"}` avec un code `4xx`/`5xx`.
- Erreur de validation (corps mal typé, champ manquant, contrainte de taille) :
  FastAPI répond `422` avec `{"detail": [{"loc", "msg", "type", ...}]}`.

| Méthode | Route canonique | Alias déprécié | Rôle | Auth |
|---|---|---|---|---|
| `POST` | `/api/search` | `/search` | recherche unifiée, fusionnée et triée | non |
| `POST` | `/api/grab` | `/grab` | envoi d'un résultat dans qBittorrent ou JDownloader | non |
| `GET` | `/api/history` | `/history` | derniers téléchargements enregistrés | non |
| `GET` | `/api/sources` | `/sources` | état de chaque source | non |
| `GET` | `/api/health` | `/health` | vivacité globale + état de la maintenance | non |
| `GET` | `/api/readyz` | `/readyz` | disponibilité réelle, sonde du HEALTHCHECK Docker | non |
| `POST` | `/api/maintenance/run` | `/maintenance/run` | déclenche une passe de maintenance | `Bearer` |

Les sections ci-dessous décrivent le contrat des routes canoniques ; chaque
alias renvoie exactement la même réponse (vérifié par
`tests/test_api_paths.py`).

Un test (`tests/test_docs.py`) échoue si une route de `app/main.py` n'est pas
documentée ici, ou si une route documentée ici n'existe plus dans le code.

---

## `POST /api/search`

Interroge toutes les sources configurées **en parallèle**, fusionne les
doublons, applique les filtres, trie par pertinence puis par seeders, et
mémorise les résultats (catalogue en mémoire) pour un `/api/grab` ultérieur.

### Paramètres (corps JSON)

| Champ | Type | Requis | Défaut | Effet |
|---|---|---|---|---|
| `query` | `string` (≥ 1 caractère) | oui | — | texte recherché |
| `kind` | `string?` — `torrent` \| `ddl` | non | tous | restreint à un type de résultat |
| `min_seeders` | `integer?` | non | tous | ignore les torrents sous ce seuil (sans effet sur le DDL) |
| `max_size_gb` | `number?` | non | tous | ignore les résultats plus gros ; un résultat sans taille connue est écarté |
| `lang` | `string?` — `fr` \| `en` | non | toutes | comparaison insensible à la casse |
| `category` | `string?` | non | — | catégorie propre aux sources scrapées (`series`, `films`, `1080p`…) ; ignorée par les autres sources et si la valeur est inconnue |

Modèle : `app.models.SearchRequest`.

### Exemple de requête

```bash
curl -s -X POST http://localhost:8089/api/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"andor","min_seeders":10,"max_size_gb":20,"lang":"fr"}'
```

### Exemple de réponse (`200`)

```json
{
  "query": "andor",
  "count": 1,
  "results": [
    {
      "result_id": "6bd8750e7bc497f2141f",
      "title": "Andor.S01E01.1080p.WEB-DL.FRENCH",
      "source": "qbit_plugins",
      "kind": "torrent",
      "size": 2147483648,
      "seeders": 142,
      "leechers": 9,
      "quality": "1080p",
      "language": "fr",
      "url": "https://tracker.example/torrent/12345",
      "page_url": null,
      "magnet": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Andor",
      "info_hash": "0123456789abcdef0123456789abcdef01234567",
      "published_at": "2026-11-28T09:12:00+00:00",
      "engine": "torrentscsv"
    }
  ],
  "sources": {
    "qbit_plugins": {
      "name": "qbit_plugins",
      "kind": "torrent",
      "configured": true,
      "status": "ok",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    },
    "prowlarr": {
      "name": "prowlarr",
      "kind": "torrent",
      "configured": false,
      "status": "disabled",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    }
  }
}
```

`count` est le nombre de résultats **après** fusion et filtres. `sources`
répète l'état de chaque source au moment de la réponse (même contenu que
`/api/sources`), ce qui rend visible une source en échec sans second appel.

### Objet `Result` (`app.models.Result`)

| Champ | Type | Sens |
|---|---|---|
| `result_id` | `string` | identifiant stable, calculé (20 hex) ; à passer à `/api/grab` |
| `title` | `string` | titre de la release |
| `source` | `string` | `qbit_plugins`, `prowlarr`, `cpasbien`, `oxtorrent`, `zone_telechargement`, `extreme_down`, `annuaire_telechargement` |
| `kind` | `string` | `torrent` ou `ddl` |
| `size` | `integer?` | octets (base 1024) |
| `seeders` / `leechers` | `integer?` | `null` pour le DDL |
| `quality` | `string?` | `1080p`, `web-dl`, `bluray`… déduite du titre |
| `language` | `string?` | `fr`, `en`, ou `null` si indétectable |
| `url` | `string` | torrent : aimant, `.torrent` ou page que le plugin sait résoudre ; DDL : **uniquement** un lien de téléchargement réel |
| `page_url` | `string?` | DDL et sources scrapées : URL de la fiche d'origine |
| `magnet` | `string?` | aimant quand la source en fournit un |
| `info_hash` | `string?` | hex minuscule 40 caractères, normalisé (base32 et `urn:btih:` acceptés en entrée) |
| `published_at` | `string?` | ISO 8601 (epoch converti pour qBittorrent, date française pour le DDL) |
| `engine` | `string?` | nom du plugin qBittorrent, conservé comme provenance |

### Codes d'erreur

| Code | Cas |
|---|---|
| `422` | `query` absent ou vide (`min_length=1`), type invalide |

```json
{
  "detail": [
    {
      "type": "string_too_short",
      "loc": ["body", "query"],
      "msg": "String should have at least 1 character",
      "input": "",
      "ctx": {"min_length": 1}
    }
  ]
}
```

Une source en erreur ne produit **jamais** de `5xx` : elle est ignorée, la
réponse reste `200` et son état apparaît dans `sources` (`status: "error"`).
C'est notamment le cas d'un site scrapé injoignable ou qui répond `429`
(rate-limit) : `last_error` porte alors un message lisible et les autres
sources répondent normalement.

---

## `POST /api/grab`

Envoie un résultat dans le bon downloader. Deux entrées possibles :

1. `result_id` — un identifiant renvoyé par `/api/search` (catalogue mémoire, non
   persistant : après un redémarrage, relancer une recherche) ;
2. `url` — un lien de téléchargement direct, routé vers JDownloader sans
   recherche préalable.

### Paramètres (corps JSON)

| Champ | Type | Requis | Effet |
|---|---|---|---|
| `result_id` | `string` | l'un des deux | identifiant issu de `/api/search` |
| `url` | `string?` | l'un des deux | lien direct (JDownloader) ; prioritaire sur `result_id` s'il est fourni |
| `target` | `string?` | non | **accepté mais ignoré** : le routage se déduit du `kind` du résultat |

Modèle : `app.models.GrabRequest`. Sans `result_id` ni `url` : `400`.

### Routage effectif

| Résultat | Destination | Condition |
|---|---|---|
| torrent avec aimant ou `.torrent` | qBittorrent `torrents/add` | — |
| torrent de plugin (`source: qbit_plugins` + `engine`) | qBittorrent `search/downloadTorrent` puis `setCategory`/`setLocation` | qBittorrent ≥ 5.0 / WebAPI ≥ 2.11 |
| `kind: ddl` avec `url` réelle | JDownloader (`.crawljob` dans `JD_WATCH_DIR`) | `JD_WATCH_DIR` configuré et existant |
| tout le reste | refus explicite (`400`/`422`) | jamais d'envoi silencieux |

### Exemple — torrent (succès)

```bash
curl -s -X POST http://localhost:8089/api/grab \
  -H 'Content-Type: application/json' \
  -d '{"result_id":"6bd8750e7bc497f2141f"}'
```

```json
{
  "status": "added",
  "result_id": "6bd8750e7bc497f2141f",
  "title": "Andor.S01E01.1080p.WEB-DL.FRENCH",
  "kind": "torrent",
  "info_hash": "0123456789abcdef0123456789abcdef01234567",
  "target": "qbittorrent",
  "added_at": "2026-12-04T01:46:32+00:00",
  "path": null,
  "message": null
}
```

### Exemple — lien DDL direct (succès)

```bash
curl -s -X POST http://localhost:8089/api/grab \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://dl-protect.link/abc123?fn=Andor.S01.1080p"}'
```

```json
{
  "status": "added",
  "result_id": "ddl-8dd7053d46e1",
  "title": "abc123",
  "kind": "ddl",
  "info_hash": null,
  "target": "jdownloader",
  "added_at": "2026-12-04T01:46:23+00:00",
  "path": "/watch/dlhub-20261204-014623-cabe9723.crawljob",
  "message": null
}
```

`title` d'un envoi par URL directe est déduit du dernier segment de l'URL
(extension retirée), faute de métadonnée : passer par `result_id` quand un
titre propre compte.

### Exemple — doublon (`200`, `status: "duplicate"`)

```json
{
  "status": "duplicate",
  "result_id": "ddl-8dd7053d46e1",
  "title": "abc123",
  "kind": "ddl",
  "info_hash": null,
  "target": "jdownloader",
  "added_at": "2026-12-04T01:46:23+00:00",
  "path": null,
  "message": "déjà envoyé le 2026-12-04T01:46:23+00:00"
}
```

Un doublon n'est **pas** une erreur HTTP : c'est un `200`, avec la date du
premier envoi. La clé d'anti-doublon est l'`info_hash` pour un torrent, l'URL
normalisée (`dl:<url>`, paramètres de traçage retirés) pour le DDL. Seuls les
statuts `added`/`completed` bloquent ; un envoi `failed` reste rejouable.

### Objet `GrabResponse` (`app.models.GrabResponse`)

| Champ | Type | Sens |
|---|---|---|
| `status` | `string` | `added`, `duplicate` |
| `result_id` | `string` | identifiant du résultat (ou `ddl-<sha1 tronqué>` pour une URL directe) |
| `title` | `string?` | titre enregistré |
| `kind` | `string?` | `torrent` ou `ddl` |
| `info_hash` | `string?` | hash du torrent ajouté, si connu |
| `target` | `string?` | `qbittorrent` ou `jdownloader` |
| `added_at` | `string?` | ISO 8601 UTC de l'envoi |
| `path` | `string?` | DDL : chemin du `.crawljob` écrit |
| `message` | `string?` | raison du doublon |

### Codes d'erreur

| Code | Cas | `detail` (réel) |
|---|---|---|
| `400` | ni `result_id` ni `url` | `fournir result_id ou url` |
| `400` | URL non routable (ni aimant, ni `.torrent`, ni plugin connu) | `URL non routable : …` |
| `400` | résultat sans aimant ni URL | `résultat sans aimant ni URL de torrent` |
| `400` | `JD_WATCH_DIR` vide ou dossier absent, URL vide/multiligne | `JD_WATCH_DIR vide : …` / `dossier surveillé introuvable : …` |
| `404` | `result_id` inconnu du catalogue (redémarrage, autre instance) | `result_id inconnu : relancer une recherche` |
| `422` | URL de fiche de site DDL passée en direct | `URL refusée : c'est une page de site DDL, pas un lien de téléchargement. Utiliser le lien dl-protect de la fiche.` |
| `422` | résultat DDL sans lien réel (`url` vide ou égale à `page_url`) | `résultat DDL sans lien de téléchargement réel … grab refusé, aucun fichier n'a été écrit` |
| `502` | qBittorrent en échec (injoignable, ajout non constaté) | `qBittorrent: [Errno 111] Connection refused` |
| `502` | JDownloader n'a pas consommé le `.crawljob` dans `JD_CONSUME_TIMEOUT` | `JDownloader: <fichier> toujours présent après 60 s …` |

Un `502` côté JDownloader laisse une ligne `status: "failed"` en historique ;
un `502` côté qBittorrent n'écrit **aucune** ligne.

---

## `GET /api/history`

Derniers envois enregistrés, du plus récent au plus ancien.

### Paramètres (query string)

| Paramètre | Type | Requis | Défaut | Contrainte |
|---|---|---|---|---|
| `limit` | `integer` | non | `30` | `1 ≤ limit ≤ 200` |

### Exemple de requête

```bash
curl -s 'http://localhost:8089/api/history?limit=5'
```

### Exemple de réponse (`200`)

```json
{
  "limit": 5,
  "count": 1,
  "downloads": [
    {
      "id": 1,
      "hash": "ddl:https://dl-protect.link/abc123?fn=Andor.S01.1080p",
      "title": "abc123",
      "source": "direct",
      "kind": "ddl",
      "target": "jdownloader",
      "added_at": "2026-12-04T01:46:23+00:00",
      "status": "added"
    }
  ]
}
```

`hash` est la clé d'anti-doublon telle qu'enregistrée : info-hash hex pour un
torrent, `ddl:<url normalisée>` pour le DDL. `status` vaut `added` (ou
`completed` si un futur lot le renseigne) pour un envoi abouti, `failed` pour
un échec rejouable.

### Codes d'erreur

| Code | Cas |
|---|---|
| `422` | `limit` non entier, `< 1` ou `> 200` |

---

## `GET /api/sources`

État de chaque source déclarée (configurée ou non), sans lancer de sonde.

### Paramètres

Aucun.

### Exemple de requête

```bash
curl -s http://localhost:8089/api/sources
```

### Exemple de réponse (`200`)

```json
{
  "sources": [
    {
      "name": "qbit_plugins",
      "kind": "torrent",
      "configured": true,
      "status": "ok",
      "last_error": null,
      "last_checked": "2026-12-04T01:46:23+00:00",
      "last_latency_ms": 42,
      "last_result_count": 0
    },
    {
      "name": "prowlarr",
      "kind": "torrent",
      "configured": false,
      "status": "disabled",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    }
  ]
}
```

### Objet `SourceState` (`app.sources.base.SourceState.as_dict`)

| Champ | Type | Sens |
|---|---|---|
| `name` | `string` | nom de la source |
| `kind` | `string` | `torrent` ou `ddl` |
| `configured` | `boolean` | variables d'environnement complètes |
| `status` | `string` | `ok`, `degraded`, `error`, `disabled`, `unknown` |
| `last_error` | `string?` | message court, y compris pour `degraded` |
| `last_checked` | `string?` | ISO 8601 UTC du dernier contrôle |
| `last_latency_ms` | `integer?` | durée du dernier contrôle |
| `last_result_count` | `integer` | résultats du dernier appel |

`degraded` et `error` ne sont pas interchangeables : `degraded` = la source
répond mais ne rend rien d'exploitable (0 résultat, 403 Cloudflare, plugin
désactivé) ; `error` = injoignable (DNS, TLS, délai, connexion refusée).
`disabled` = non configurée, aucune requête émise.

### Codes d'erreur

Aucun code applicatif : `200` systématiquement.

---

## `GET /api/health`

Vivacité globale, état des sources et état du planificateur de maintenance.
Public : lit un état déjà calculé, ne lance aucune action.

### Paramètres

Aucun.

### Exemple de requête

```bash
curl -s http://localhost:8089/api/health
```

### Exemple de réponse (`200`)

Extrait réel (une source sur deux, les deux travaux de maintenance) :

```json
{
  "status": "ok",
  "version": "0.6.0",
  "sources": {
    "qbit_plugins": {
      "name": "qbit_plugins",
      "kind": "torrent",
      "configured": true,
      "status": "ok",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    }
  },
  "maintenance": {
    "enabled": true,
    "started_at": "2026-12-04T01:46:16+00:00",
    "jobs": {
      "liveness": {
        "name": "liveness",
        "enabled": true,
        "interval_s": 86400.0,
        "running": false,
        "last_run": null,
        "next_run": "2026-12-05T01:46:16+00:00",
        "last_status": null,
        "last_error": null,
        "last_duration_ms": null,
        "runs": 0,
        "failures": 0,
        "skipped": 0,
        "last_result": null
      },
      "plugins": {
        "name": "plugins",
        "enabled": false,
        "interval_s": 43200.0,
        "running": false,
        "last_run": null,
        "next_run": null,
        "last_status": null,
        "last_error": null,
        "last_duration_ms": null,
        "runs": 0,
        "failures": 0,
        "skipped": 0,
        "last_result": null
      }
    }
  }
}
```

`status` vaut `degraded` dès qu'une source **configurée** est en `error` ou
`degraded`, sinon `ok`. `maintenance` vaut exactement `{"enabled": false}`
quand `MAINTENANCE_ENABLED=0` ; sinon il porte `started_at` et un objet par
travail (`liveness`, `plugins`), avec `last_run`/`next_run` en ISO 8601 UTC,
`last_status`, `last_duration_ms`, `runs`, `failures`, `skipped` et
`last_result` (dernier rapport complet de la passe). `jobs.plugins.enabled`
est `false` quand qBittorrent n'est pas configuré (aucune fonction associée).

### Codes d'erreur

Aucun code applicatif : `200` systématiquement.

---

## `GET /api/readyz`

Sonde de **disponibilité** : c'est elle qu'interroge le `HEALTHCHECK` de
l'image (`Dockerfile`, `curl -fsS "http://127.0.0.1:${PORT:-8089}/api/readyz"`) et
le healthcheck de `docker-compose.yml`. `curl -f` rend un `503` comme un échec :
au bout de `--retries=3` le conteneur passe `unhealthy`. C'est la différence
avec `/api/health`, qui répond toujours `200` pour ne pas casser les clients
existants.

Deux causes de `not-ready` :

- une source **configurée** est en `error` ou `degraded` (qBittorrent ou
  Prowlarr injoignable, recherche cassée) ;
- `DDL_ENABLED=1` avec `JD_WATCH_DIR` renseigné et ce dossier n'est pas un vrai
  point de montage (`/proc/self/mountinfo`) : les `.crawljob` seraient écrits
  dans la couche éphémère du conteneur puis perdus au redémarrage.

Une source configurée mais jamais sondée (`unknown`) ne bloque **pas** : le
premier démarrage doit rester possible. Comme `/api/health`, la route est publique
et ne lit qu'un état déjà calculé — aucune action, aucun accès réseau, aucune
authentification.

### Paramètres

Aucun.

### Exemple de requête

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8089/api/readyz
```

### Exemple de réponse (`200`) — prêt

Réponse réelle, aucune source configurée (les deux sources sont `disabled`) :

```json
{
  "status": "ready",
  "version": "0.6.0",
  "problems": [],
  "sources": {
    "qbit_plugins": {
      "name": "qbit_plugins",
      "kind": "torrent",
      "configured": false,
      "status": "disabled",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    },
    "prowlarr": {
      "name": "prowlarr",
      "kind": "torrent",
      "configured": false,
      "status": "disabled",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    }
  }
}
```

### Exemple de réponse (`503`) — dégradé

Réponse réelle avec qBittorrent configuré mais en erreur (l'état est forcé,
aucun réseau requis) :

```json
{
  "status": "not-ready",
  "version": "0.6.0",
  "problems": [
    "source qbit_plugins: error"
  ],
  "sources": {
    "qbit_plugins": {
      "name": "qbit_plugins",
      "kind": "torrent",
      "configured": true,
      "status": "error",
      "last_error": "injoignable",
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    },
    "prowlarr": {
      "name": "prowlarr",
      "kind": "torrent",
      "configured": false,
      "status": "disabled",
      "last_error": null,
      "last_checked": null,
      "last_latency_ms": null,
      "last_result_count": 0
    }
  }
}
```

`problems` liste une entrée lisible par cause (`source <nom>: <statut>`, ou le
message du dossier de veille non monté) ; le corps reste structurellement
identique entre `200` et `503`, seul `status` et le code HTTP changent.

### Codes d'erreur

| Code | Cas |
|---|---|
| `200` | `status: "ready"`, `problems` vide |
| `503` | `status: "not-ready"` : source configurée en `error`/`degraded`, ou dossier de veille DDL non monté |

---

## `POST /api/maintenance/run`

Déclenche immédiatement une passe de maintenance (diagnostic, cron externe).
Sert au pilotage, pas à l'alerte : dl-hub n'émet aucune notification sortante.

### Authentification

- Jeton attendu dans l'en-tête `Authorization: Bearer <jeton>`, comparé à
  `MAINTENANCE_TOKEN` à temps constant (`secrets.compare_digest`), schéma
  `Bearer` obligatoire (insensible à la casse).
- **`MAINTENANCE_TOKEN` vide (défaut) → la route n'existe pas** : `404`. Aucun
  déclencheur n'est ouvert par défaut sur une application qui écoute `0.0.0.0`.
- Jeton configuré mais en-tête absent, mal formé ou faux → `401` avec
  `WWW-Authenticate: Bearer`.
- `MAINTENANCE_ENABLED=0` (jeton configuré) → `503` `maintenance désactivée`.

### Paramètres (query string)

| Paramètre | Type | Requis | Défaut | Valeurs |
|---|---|---|---|---|
| `job` | `string` | non | `all` | `all`, `liveness`, `plugins` |

### Exemple de requête

```bash
curl -s -X POST -H "Authorization: Bearer $MAINTENANCE_TOKEN" \
  'http://localhost:8089/api/maintenance/run?job=liveness'
```

### Exemple de réponse (`200`) — `job=liveness`

```json
{
  "status": "ok",
  "job": "liveness",
  "result": {
    "run_at": "2026-12-04T01:46:23+00:00",
    "duration_ms": 0,
    "query": "matrix",
    "counts": {"ok": 0, "degraded": 0, "error": 0, "disabled": 2},
    "sources": {
      "qbit_plugins": {"name": "qbit_plugins", "kind": "torrent", "configured": false,
                       "status": "disabled", "last_error": null, "last_checked": null,
                       "last_latency_ms": null, "last_result_count": 0},
      "prowlarr": {"name": "prowlarr", "kind": "torrent", "configured": false,
                   "status": "disabled", "last_error": null, "last_checked": null,
                   "last_latency_ms": null, "last_result_count": 0}
    }
  }
}
```

### Exemple de réponse (`200`) — `job=all`

Extrait réel (les entrées `sources` sont réduites à quelques clés ; la forme
complète est celle de `job=liveness`) :

```json
{
  "status": "ok",
  "jobs": {
    "liveness": {
      "status": "ok",
      "job": "liveness",
      "result": {
        "run_at": "2026-12-04T01:46:23+00:00",
        "duration_ms": 0,
        "query": "matrix",
        "counts": {"ok": 0, "degraded": 0, "error": 0, "disabled": 2},
        "sources": {
          "qbit_plugins": {"name": "qbit_plugins", "status": "disabled", "configured": false},
          "prowlarr": {"name": "prowlarr", "status": "disabled", "configured": false}
        }
      }
    },
    "plugins": {"status": "disabled", "job": "plugins"}
  }
}
```

Avec `job=all`, la clé est `jobs` (un objet) et non `job`+`result` : un client
doit gérer les deux formes.

### Réponse d'un travail désactivé ou occupé

```json
{"status": "disabled", "job": "plugins"}
```

```json
{"status": "busy", "job": "liveness"}
```

`busy` signifie qu'une passe du même travail est déjà en cours : elle n'est
jamais doublée (compteur `skipped` incrémenté dans `/api/health`). `disabled`
signifie qu'aucune fonction n'est associée au travail (par exemple les plugins
sans qBittorrent configuré).

Rapport de la passe `plugins` (résumé des clés) : `run_at`, `duration_ms`,
`sources` (une entrée par URL : `source`, `plugin`, `action`, `remote_version`,
`installed_version`, `error`), et les listes `installed`, `updated`,
`unchanged`, `failed`, plus `plugins_total` et `plugins_enabled`. Un
`installPlugin` qui répond `200` sans rien installer ressort en `failed` avec
un message explicite — jamais en succès.

### Codes d'erreur

| Code | Cas | `detail` (réel) |
|---|---|---|
| `400` | `job` hors `all`/`liveness`/`plugins` | `job inconnu: nope` |
| `401` | en-tête absent ou jeton faux | `jeton de maintenance requis (Authorization: Bearer)` |
| `404` | `MAINTENANCE_TOKEN` non configuré (route inexistante) | `Not Found` |
| `503` | `MAINTENANCE_ENABLED=0` | `maintenance désactivée` |

---

## Variables utiles au contrat

| Variable | Effet sur l'API |
|---|---|
| `PORT` / `HOST` | port et interface d'écoute (`python -m app.main` seulement) |
| `DLHUB_DB_PATH` | base SQLite de `/api/history` |
| `QBIT_*` | active la source `qbit_plugins` et le routage torrent |
| `PROWLARR_URL` + `PROWLARR_API_KEY` | active la source `prowlarr` |
| `JD_WATCH_DIR` | active l'envoi DDL ; vide = `/api/grab` DDL en `400` |
| `DDL_ENABLED` | ajoute ou retire les parseurs DDL de `/api/search` |
| `MAINTENANCE_ENABLED` | `0` → `/api/maintenance/run` en `503`, `/api/health` sans travaux |
| `MAINTENANCE_TOKEN` | vide → `/api/maintenance/run` en `404` |
| `QBIT_GRAB_TIMEOUT` | attente max. de l'apparition d'un torrent après un grab plugin |
| `JD_CONSUME_TIMEOUT` | attente max. de consommation d'un `.crawljob` |

Les identifiants ne sont jamais acceptés en paramètre : tout vient de
l'environnement (`app/config.py`).
