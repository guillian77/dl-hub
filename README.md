# dl-hub

Service d'automatisation de recherche et de téléchargement (torrent + DDL) pour un
homelab Unraid, piloté depuis un agent Discord.

- Recherche unifiée : plugins qBittorrent, indexeurs Prowlarr, parseurs DDL maison.
- Routage automatique : aimant/.torrent → qBittorrent, lien direct → JDownloader.
- Historique SQLite anti-doublon, mise à jour automatique des sources.

La spécification fonctionnelle vit dans [`docs/SPEC.md`](docs/SPEC.md).
Le protocole de l'équipe de développement est dans [`CONTRIBUTING.md`](CONTRIBUTING.md).

## État

Lot 1 (socle torrent) implémenté : recherche qBittorrent + Prowlarr, routeur
torrent, historique SQLite et API HTTP.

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
| `PORT` | Port d'écoute HTTP | `8089` |
| `HOST` | Adresse d'écoute HTTP | `0.0.0.0` |

## Lancement local

```bash
python3.11 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

export QBIT_URL=http://127.0.0.1:8080 QBIT_USER=admin QBIT_PASS=...
export PROWLARR_URL=http://127.0.0.1:9696 PROWLARR_API_KEY=...
export DLHUB_DB_PATH=./dlhub.db
export PORT=8089

python -m app.main
```

`python -m app.main` lance uvicorn en honorant `PORT` et `HOST`. Le lancement
`uvicorn app.main:app --host 0.0.0.0 --port 8089` reste possible, mais le port y
est alors codé en dur et `PORT` est ignoré.

## API

```bash
# Recherche fusionnée et dédoublonnée
curl -s -X POST http://localhost:8089/search \
  -H 'Content-Type: application/json' \
  -d '{"query":"andor","min_seeders":10,"max_size_gb":20,"lang":"fr"}'

# Envoi d'un résultat dans qBittorrent (result_id issu de /search)
curl -s -X POST http://localhost:8089/grab \
  -H 'Content-Type: application/json' \
  -d '{"result_id":"<result_id>"}'

# Historique (30 derniers par défaut, plus récent d'abord)
curl -s 'http://localhost:8089/history?limit=30'

# Santé et état des sources
curl -s http://localhost:8089/health
curl -s http://localhost:8089/sources
```

Une source en erreur n'interrompt jamais la recherche : les résultats des autres
sources sont renvoyés avec HTTP 200, et l'échec apparaît dans `/health` et
`/sources` (`status: "error"`, `last_error`).

## Tests

```bash
python -m pytest -q
```

Les tests d'intégration démarrent de faux serveurs HTTP locaux (aucun accès
réseau externe). Les tests e2e réels sont sautés automatiquement si `QBIT_URL`
ou `PROWLARR_URL` ne sont pas définis.
