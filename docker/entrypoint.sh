#!/bin/sh
#
# Entrypoint de dl-hub, inspiré des images LinuxServer.
#
#  1. applique UMASK (défaut 022) ;
#  2. si le conteneur démarre en root, aligne l'utilisateur `dlhub` sur
#     PUID/PGID (défaut 99/100 = nobody:users sur Unraid), rend les dossiers
#     d'écriture accessibles, puis abandonne les privilèges avec gosu ;
#  3. si le conteneur est déjà lancé avec un utilisateur non root (docker run
#     --user, rootless, Kubernetes), ne tente aucun privilège et exécute
#     directement la commande.
#
# Aucun identifiant n'est en dur : tout vient de l'environnement.
set -eu

PUID="${PUID:-99}"
PGID="${PGID:-100}"
UMASK="${UMASK:-022}"
JD_WATCH_STRICT="${JD_WATCH_STRICT:-0}"

umask "$UMASK"

log() {
    printf '%s [entrypoint] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

# Refus de démarrer, uniquement si l'opérateur l'a demandé.
strict_watch_exit() {
    if [ "$JD_WATCH_STRICT" = "1" ]; then
        log "JD_WATCH_STRICT=1 : arrêt. Montez le dossier FolderWatch sur ${JD_WATCH_DIR} ou passez JD_WATCH_STRICT=0."
        exit 1
    fi
}

# Dossier de données : entièrement possédé par dl-hub, donc chown récursif.
# La base et ses journaux WAL (-wal/-shm) doivent suivre un changement de
# PUID, sinon SQLite échoue en « readonly database » après restauration ou
# changement d'UID, alors que le dossier, lui, est inscriptible.
prepare_data_dir() {
    dir="$1"
    [ -n "$dir" ] || return 0
    if [ ! -d "$dir" ]; then
        mkdir -p "$dir" 2>/dev/null || true
    fi
    if [ ! -d "$dir" ]; then
        log "dossier de données absent et non créable : $dir (ignoré)"
        return 0
    fi
    chown -R "$PUID:$PGID" "$dir" 2>/dev/null || true
    if ! gosu "$PUID:$PGID" test -w "$dir" 2>/dev/null; then
        log "non inscriptible : $dir — vérifiez PUID=$PUID / PGID=$PGID et les droits du montage"
    fi
}

# Le test d'inscriptibilité du dossier ne prouve rien pour SQLite : un fichier
# d'un autre UID dans un dossier inscriptible reste en lecture seule.
check_db_files() {
    base="${DLHUB_DB_PATH:-}"
    [ -n "$base" ] || return 0
    for file in "$base" "$base-wal" "$base-shm"; do
        [ -f "$file" ] || continue
        if ! gosu "$PUID:$PGID" test -w "$file" 2>/dev/null; then
            log "base non inscriptible : $file — chown -R $PUID:$PGID impossible (montage en lecture seule ou fichier d'un autre conteneur ?)"
        fi
    done
}

# Dossier de veille : jamais créé ici. Le créer dans la couche éphémère
# masquerait un montage oublié, et /grab échouerait en 502 après 60 s.
# On ne chown que le dossier : il peut contenir des fichiers d'un autre UID.
check_watch_dir() {
    dir="$1"
    [ -n "$dir" ] || return 0
    if [ ! -d "$dir" ]; then
        log "dossier de veille absent : $dir — montez le FolderWatch JDownloader sur ce chemin"
        strict_watch_exit
        return 0
    fi
    chown "$PUID:$PGID" "$dir" 2>/dev/null || true
    if ! gosu "$PUID:$PGID" test -w "$dir" 2>/dev/null; then
        log "non inscriptible : $dir — vérifiez PUID=$PUID / PGID=$PGID et les droits du montage"
    fi

    # Un point de montage réel (volume Docker, bind mount, tmpfs) apparaît
    # dans /proc/self/mountinfo. La vérification est partagée avec /readyz.
    mount_status=0
    if command -v python3 >/dev/null 2>&1; then
        reason="$(PYTHONPATH="/app:${PWD}${PYTHONPATH:+:$PYTHONPATH}" python3 -m app.health "$dir" 2>&1)" \
            || mount_status=$?
    else
        reason="vérification de montage impossible (python3 absent)"
        mount_status=1
    fi
    case "$mount_status" in
        0)
            log "dossier de veille monté : $dir"
            ;;
        3)
            log "$reason"
            log "les .crawljob seraient perdus au prochain remplacement du conteneur (JD_WATCH_STRICT=1 pour refuser de démarrer)"
            strict_watch_exit
            ;;
        *)
            log "dossier de veille non vérifiable : ${reason:-code $mount_status}"
            ;;
    esac
}

if [ "$(id -u)" != "0" ]; then
    log "démarrage non root (uid $(id -u)) : PUID/PGID ignorés"
    exec "$@"
fi

# --- alignement de l'utilisateur sur PUID/PGID -------------------------------
if [ "$(id -g dlhub 2>/dev/null || echo '')" != "$PGID" ]; then
    groupmod --non-unique --gid "$PGID" dlhub 2>/dev/null \
        || groupadd --non-unique --gid "$PGID" dlhub
fi
if [ "$(id -u dlhub 2>/dev/null || echo '')" != "$PUID" ]; then
    usermod --non-unique --uid "$PUID" --gid "$PGID" dlhub
fi

# Un chemin relatif (dlhub.db) ne doit pas créer de dossier parasite.
case "${DLHUB_DB_PATH:-}" in
    */*) prepare_data_dir "${DLHUB_DB_PATH%/*}" ;;
esac
check_db_files
check_watch_dir "${JD_WATCH_DIR:-}"

log "uid=$PUID gid=$PGID umask=$UMASK ; démarrage : $*"
exec gosu "$PUID:$PGID" "$@"
