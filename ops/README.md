# ops — exploiter dl-hub depuis un agent

Tout ce qui n'est pas dans le code de l'application : scripts d'agent, skill,
liste de téléchargements, définitions de tâches planifiées et procédure de
restauration. **Aucun secret, aucune donnée personnelle** ici.

## Prérequis

1. Le conteneur dl-hub tourne (voir `docs/INSTALL.md`), joignable sur son port `8089`.
2. Un agent Hermes, avec accès au système de fichiers de son conteneur.

## Installation, en trois étapes

```bash
# 1. récupérer les scripts et le skill
cd /opt/data && ./ops/restore.sh            # adapte HERMES_HOME si besoin

# 2. renseigner l'adresse du conteneur
cp ops/variables.example /opt/data/dl-hub.env
$EDITOR /opt/data/dl-hub.env                # DLHUB_URL, QBIT_URL, identifiants

# 3. vérifier
python3 /opt/data/scripts/dlhub_digest.py
```

Les scripts lisent `DLHUB_URL` et `QBIT_URL` dans l'environnement, puis dans
`/opt/data/dl-hub.env`. Aucune adresse n'est codée en dur.

## Ce que fait chaque script

| Script | Rôle |
|---|---|
| `dlhub_search.py "requête" [--kind torrent\|ddl]` | liste numérotée des résultats, mémorisée pour l'appel suivant |
| `dlhub_grab.py <numéro>` | lance le téléchargement du résultat choisi |
| `dlhub_wishlist.py` | gère `dl-hub-wishlist.json` de façon autonome (sources françaises uniquement) |
| `dlhub_monitor.py` | suit une série : progression et nouvelles sources VF |
| `dlhub_alert.py` | alerte si une source change d'état ou si le service tombe |
| `dlhub_status.py` | résumé du dépôt GitHub quand il change |
| `dlhub_digest.py` | bilan quotidien (version, sources, interface, téléchargements) |

Tous sont silencieux quand il n'y a rien à dire : sortie vide = aucun message.

## Liste de téléchargements

Copier `wishlist.example.json` vers `/opt/data/dl-hub-wishlist.json` et décrire
ses envies :

```json
{"items": [{"id": "ma-serie-s01", "label": "Ma série S01",
            "query": "ma serie s01 french", "season": "s01",
            "kind": "torrent", "min_seeders": 2, "allow_ddl": false}]}
```

Le gestionnaire ne retient que les titres **explicitement français**
(`FRENCH`, `TRUEFRENCH`, `VFF`), écarte les « MULTi » sans mention française et
les packs multi-saisons, privilégie la qualité puis les seeders, et lance.

## Tâches planifiées

Elles ne sont pas des fichiers : elles se recréent avec l'outil `cronjob_manage`
de l'agent. `crons.json` en donne la liste, la cadence et le script associé.
Toutes tournent en mode `no_agent` (le script est le job, aucun LLM).

## Limite connue

Les liens `dl-protect.link` des sites DDL exigent un captcha Cloudflare
Turnstile que JDownloader ne résout pas : un clic manuel reste nécessaire par
fichier. Les torrents français en 720p passent, le 1080p VFF demande un
traqueur privé.
