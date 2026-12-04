#!/bin/sh
#
# Sauvegarde cohérente de la base SQLite de dl-hub.
#
#   ./scripts/backup.sh [dossier_destination]
#
# Variables :
#   DLHUB_DB_PATH   base à sauvegarder (défaut /data/dlhub.db)
#   BACKUP_DIR      destination par défaut (défaut /data/backups)
#   BACKUP_KEEP     nombre de sauvegardes conservées (défaut 7, 0 = illimité)
#
# Utilise l'API de sauvegarde de sqlite3 (`Connection.backup`), qui produit un
# instantané cohérent même si dl-hub écrit en parallèle — une simple copie de
# fichier peut capturer un journal en cours. La copie est ensuite vérifiée avec
# `PRAGMA integrity_check` et le nombre de lignes d'historique est affiché.
set -eu

DB="${DLHUB_DB_PATH:-/data/dlhub.db}"

# Lancé depuis l'hôte (cas documenté dans docs/INSTALL.md), /data n'existe pas.
# Repli sur le dossier appdata du dépôt (déploiement docker compose) avant
# d'échouer avec la marche à suivre.
if [ ! -f "$DB" ]; then
    SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
    for candidate in "$SCRIPT_DIR/../appdata/dlhub.db"; do
        if [ -f "$candidate" ]; then
            DB="$candidate"
            break
        fi
    done
fi

DEST="${1:-${BACKUP_DIR:-$(dirname -- "$DB")/backups}}"
KEEP="${BACKUP_KEEP:-7}"

if [ ! -f "$DB" ]; then
    echo "backup: base introuvable: $DB" >&2
    echo "backup: renseignez DLHUB_DB_PATH (ex. DLHUB_DB_PATH=/mnt/user/appdata/dl-hub/dlhub.db $0 [dossier_destination])" >&2
    echo "backup: ou lancez le script dans le conteneur, où /data/dlhub.db existe." >&2
    exit 1
fi

mkdir -p "$DEST"
STAMP="$(date -u '+%Y%m%d-%H%M%S')"
TARGET="$DEST/dlhub-$STAMP.db"
TMP="$TARGET.part"

python3 - "$DB" "$TMP" <<'PY'
import sqlite3
import sys

source_path, target_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
dst = sqlite3.connect(target_path)
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
PY

python3 - "$TMP" <<'PY'
import sqlite3
import sys

conn = sqlite3.connect(sys.argv[1])
try:
    status = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if status != "ok":
        raise SystemExit(f"backup: integrity_check = {status}")
    try:
        count = conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
    except sqlite3.OperationalError:
        count = 0
    print(f"backup: integrity_check=ok downloads={count}")
finally:
    conn.close()
PY

mv "$TMP" "$TARGET"
echo "backup: $TARGET"

if [ "$KEEP" -gt 0 ] 2>/dev/null; then
    # Rotation : ne garde que les KEEP fichiers les plus récents.
    ls -1t "$DEST"/dlhub-*.db 2>/dev/null | tail -n "+$((KEEP + 1))" | while IFS= read -r old; do
        rm -f -- "$old"
        echo "backup: rotation, supprimé $old"
    done
fi
