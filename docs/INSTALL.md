# Installation de dl-hub sur Unraid

dl-hub tourne dans un conteneur unique, sans dépendance à un démon Docker
interne. Il expose une API HTTP sur le port **8089** et écrit sa base SQLite
dans `/data` (appdata) et ses fichiers `.crawljob` dans le dossier surveillé de
JDownloader (`/watch`).

## 1. Prérequis

- Unraid avec le plugin **Docker** activé.
- qBittorrent **5.0+** (WebAPI 2.11+) si vous utilisez la recherche par plugins,
  ou seulement Prowlarr pour les aimants/`.torrent`.
- JDownloader avec le **FolderWatch activé** et un dossier de veille partagé
  avec le conteneur (voir §4).
- L'image `ghcr.io/guillian77/dl-hub:latest` construite et publiée, ou une
  image construite localement (`docker build -t dl-hub:test .`).

## 2. Construire l'image (facultatif si elle est déjà publiée)

Sur n'importe quelle machine avec Docker :

```bash
git clone https://github.com/guillian77/dl-hub.git
cd dl-hub
docker build -t ghcr.io/guillian77/dl-hub:latest .
```

L'image est construite en deux étapes (venv puis runtime `python:3.11-slim`),
tourne avec l'utilisateur `dlhub` (uid/gid 1000 à la construction) ajusté au
démarrage sur `PUID`/`PGID`, et ne contient aucun identifiant.

## 3. Déployer avec le template Unraid

1. Télécharger le template sur l'Unraid :

   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/dl-hub.xml \
     https://raw.githubusercontent.com/guillian77/dl-hub/master/templates/dl-hub.xml
   ```

2. Dans l'interface Unraid : **Docker → Add Container**, choisir `dl-hub`
   dans la liste des templates utilisateur.
3. Renseigner :
   - **Appdata** : `/mnt/user/appdata/dl-hub` (créé automatiquement) ;
   - **Dossier de veille JDownloader** : le dossier FolderWatch de JDownloader,
     par exemple `/mnt/user/appdata/jdownloader/watch` ;
   - **URL / utilisateur / mot de passe qBittorrent** ;
   - **URL Prowlarr** et **clé d'API** ;
   - **Jeton de maintenance** (recommandé) : chaîne aléatoire, exigée par
     `POST /maintenance/run` ;
   - laisser **PUID=99**, **PGID=100**, **UMASK=022** sauf besoin particulier.
4. **Apply**. Le conteneur démarre, le healthcheck interroge `/health` toutes
   les 30 s (démarrage toléré 20 s).

Vérification immédiate depuis un shell Unraid :

```bash
curl -s http://192.168.1.10:8089/health | python3 -m json.tool
docker exec dl-hub id          # uid=99 gid=100
docker inspect --format '{{.State.Health.Status}}' dl-hub
```

## 4. Côté JDownloader : dossier surveillé

dl-hub ne parle pas à JDownloader par API : il **dépose des fichiers
`.crawljob`** dans un dossier que JDownloader surveille.

1. Dans JDownloader : **Settings → FolderWatch** (ou *Dossier surveillé*),
   activer la fonction et noter le dossier, par exemple
   `/config/watch` dans le conteneur JDownloader.
2. Ce dossier doit être **le même dossier hôte** que celui monté sur `/watch`
   dans dl-hub. Exemple Unraid :
   - JDownloader : `/mnt/user/appdata/jdownloader/watch` → `/config/watch` ;
   - dl-hub : `/mnt/user/appdata/jdownloader/watch` → `/watch`.
3. Le montage doit être **lecture-écriture** (`Mode=rw` dans le template).
   Si dl-hub tourne avec `PUID=99`/`PGID=100`, ce dossier doit être accessible
   en écriture à cet utilisateur ; sinon l'entrypoint affiche
   `non inscriptible : /watch — vérifiez PUID/PGID` au démarrage et `/grab`
   répond `400`.
4. JDownloader doit avoir le plugin `dl-protect` (ou équivalent) : les liens
   extraits sont des liens `dl-protect.link`, et la résolution peut demander un
   captcha, comme dans un navigateur.

Sans FolderWatch actif, dl-hub écrit le fichier mais JDownloader ne le consomme
pas : `/grab` répond `502` après `JD_CONSUME_TIMEOUT` (60 s) et l'historique
marque l'envoi en `failed`.

## 5. Variables d'environnement

Toutes les variables sont documentées dans le [README](../README.md#configuration).
Les plus importantes pour le déploiement :

| Variable | Rôle | Défaut conteneur |
|---|---|---|
| `PUID` / `PGID` | propriétaire des fichiers écrits | `99` / `100` |
| `UMASK` | masque de création des fichiers | `022` |
| `PORT` | port HTTP interne | `8089` |
| `DLHUB_DB_PATH` | base SQLite | `/data/dlhub.db` |
| `JD_WATCH_DIR` | dossier surveillé (chemin interne) | `/watch` |
| `QBIT_URL` / `QBIT_USER` / `QBIT_PASS` | API qBittorrent | vides |
| `PROWLARR_URL` / `PROWLARR_API_KEY` | API Prowlarr | vides |
| `MAINTENANCE_TOKEN` | jeton Bearer de `/maintenance/run` | vide (endpoint 404) |
| `PLUGIN_SOURCES` | URL `.py` de plugins, séparées par des virgules | liste du code |

Aucune valeur secrète n'est écrite dans l'image, le template ou le compose :
tout passe par l'environnement du conteneur.

## 6. Déploiement hors Unraid (docker compose)

Créer un `.env` dans le dossier du dépôt (compose le lit automatiquement) :

```bash
cat > .env <<'EOF'
QBIT_URL=http://192.168.1.10:8080
QBIT_USER=admin
QBIT_PASS=
PROWLARR_URL=http://192.168.1.10:9696
PROWLARR_API_KEY=
MAINTENANCE_TOKEN=
JD_WATCH_DIR_HOST=/srv/jdownloader/watch
EOF
docker compose up -d --build
curl -s http://localhost:8089/health
```

Le fichier `docker-compose.yml` monte `./appdata` sur `/data` et
`${JD_WATCH_DIR_HOST:-./jdownloader-watch}` sur `/watch`. Les deux dossiers
sont créés au premier démarrage.

## 7. Sauvegarde et restauration

La base SQLite contient l'historique anti-doublon. Elle survit au redémarrage
tant que `/data` est un volume persistant.

```bash
# Sauvegarde cohérente (API sqlite3.backup) + rotation des 7 dernières
./scripts/backup.sh /mnt/user/appdata/dl-hub/backups

# Vérification
python3 -c "import sqlite3;print(sqlite3.connect('/chemin/dlhub-20261204-120000.db').execute('PRAGMA integrity_check').fetchone())"
```

Restauration dans une instance neuve :

```bash
docker stop dl-hub
cp /mnt/user/appdata/dl-hub/backups/dlhub-<horodatage>.db /mnt/user/appdata/dl-hub/dlhub.db
docker start dl-hub
curl -s "http://localhost:8089/history?limit=30" | python3 -c "import sys,json;print(len(json.load(sys.stdin)['downloads']))"
```

Le nombre d'entrées doit être identique à celui d'avant la sauvegarde.

## 8. Mise à jour de l'image

```bash
# Unraid : Docker → dl-hub → Force Update, ou
docker pull ghcr.io/guillian77/dl-hub:latest
docker restart dl-hub
```

La base et la configuration sont dans `/data` et dans l'environnement du
conteneur : un remplacement d'image ne les perd pas.

## 9. Limites connues

- **Image non construite ni testée dans l'environnement de développement de ce
  lot** : il n'y avait pas de démon Docker. Le Dockerfile, le template et le
  compose sont validés statiquement (test `tests/test_lot4_config.py`) et
  l'application a été lancée en local avec exactement les variables du
  template, mais `docker build`, le healthcheck Docker et l'UID réel du
  conteneur restent à vérifier au premier déploiement.
- Le port 8089 n'est pas authentifié : garder dl-hub sur le réseau local,
  derrière le pare-feu de l'Unraid.
- `MAINTENANCE_TOKEN` vide laisse `POST /maintenance/run` en `404` ; c'est
  volontaire, mais le cron Hermes ne pourra pas déclencher de passe.
- Les domaines des sites DDL changent souvent : voir la section
  [Sources DDL](../README.md#sources-ddl).
