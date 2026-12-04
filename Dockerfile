# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Étape 1 : construction de l'environnement Python isolé.
# Les dépendances sont installées dans /opt/venv, copié tel quel ensuite :
# aucun compilateur ni cache pip ne se retrouve dans l'image finale.
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install --requirement requirements.txt

# ---------------------------------------------------------------------------
# Étape 2 : image d'exécution.
# - utilisateur non root créé à l'image (dlhub, uid/gid 1000) puis adapté au
#   démarrage au PUID/PGID demandés par l'entrypoint ;
# - gosu + curl : gosu pour abandonner les privilèges sans fork, curl pour le
#   HEALTHCHECK ;
# - aucune valeur secrète n'est copiée ni figée ici (tout vient de l'env).
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:${PATH}" \
    PUID=99 \
    PGID=100 \
    UMASK=022 \
    HOST=0.0.0.0 \
    PORT=8089 \
    DLHUB_DB_PATH=/data/dlhub.db \
    JD_WATCH_DIR=/watch

# Versions apt non épinglées volontairement : gosu/curl suivent le snapshot
# Debian de python:3.11-slim, un épinglage casserait à chaque reconstruction.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends gosu curl \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 1000 dlhub \
 && useradd --uid 1000 --gid 1000 --no-create-home --home-dir /app --shell /usr/sbin/nologin dlhub \
 && mkdir -p /app /data /watch \
 && chown -R 1000:1000 /data /watch

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=1000:1000 app ./app
COPY docker/entrypoint.sh /usr/local/bin/dl-hub-entrypoint
RUN chmod 0755 /usr/local/bin/dl-hub-entrypoint

EXPOSE 8089
VOLUME ["/data"]

# L'application est interrogée sur 127.0.0.1 : le HEALTHCHECK ne dépend pas de
# adresse d'écoute publiée. /api/readyz répond 503 dès qu'une source configurée
# est en erreur ou que le dossier de veille n'est pas monté : `curl -f` rend
# alors le conteneur "unhealthy". /api/health reste un rapport 200 lisible ;
# les chemins sans préfixe restent des alias dépréciés.
# Le jeton de maintenance n'est pas nécessaire : les deux routes sont publiques
# et ne font que lire un état déjà calculé.
# Forme shell assumée : seul moyen d'honorer ${PORT} dans l'URL de sonde.
# hadolint ignore=DL3025
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-8089}/api/readyz" >/dev/null || exit 1

# Forme exec : le PID 1 est l'entrypoint, qui termine par `exec gosu ... "$@"`.
# Le CMD devient donc uvicorn lui-même : SIGTERM envoyé par `docker stop` est
# reçu par Python, et le `lifespan` FastAPI arrête proprement le planificateur.
ENTRYPOINT ["/usr/local/bin/dl-hub-entrypoint"]
CMD ["python", "-m", "app.main"]
