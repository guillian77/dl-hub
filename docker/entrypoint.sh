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

umask "$UMASK"

log() {
    printf '%s [entrypoint] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

# Crée le dossier s'il manque et vérifie que l'utilisateur cible peut y écrire.
prepare_dir() {
    dir="$1"
    [ -n "$dir" ] || return 0
    if [ ! -d "$dir" ]; then
        mkdir -p "$dir" 2>/dev/null || true
    fi
    if [ ! -d "$dir" ]; then
        log "dossier absent et non créable : $dir (ignoré)"
        return 0
    fi
    # Chown non récursif : le dossier de veille JDownloader peut contenir des
    # fichiers appartenant à un autre UID, on ne les réécrit pas.
    chown "$PUID:$PGID" "$dir" 2>/dev/null || true
    if ! gosu "$PUID:$PGID" test -w "$dir" 2>/dev/null; then
        log "non inscriptible : $dir — vérifiez PUID=$PUID / PGID=$PGID et les droits du montage"
    fi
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

prepare_db_dir() {
    # Un chemin relatif (dlhub.db) ne doit pas créer de dossier parasite.
    case "${DLHUB_DB_PATH:-}" in
        */*) prepare_dir "${DLHUB_DB_PATH%/*}" ;;
    esac
}

prepare_db_dir
prepare_dir "${JD_WATCH_DIR:-}"

log "uid=$PUID gid=$PGID umask=$UMASK ; démarrage : $*"
exec gosu "$PUID:$PGID" "$@"
