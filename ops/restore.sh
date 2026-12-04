#!/bin/sh
# Installe les artefacts d'exploitation dl-hub dans un conteneur Hermes.
# Ne touche à aucun secret : voir variables.example.
set -eu

HERMES_HOME="${HERMES_HOME:-/opt/data}"
HERE=$(cd "$(dirname "$0")" && pwd)

echo "HERMES_HOME = $HERMES_HOME"

mkdir -p "$HERMES_HOME/scripts" "$HERMES_HOME/skills/media" "$HERMES_HOME/cache"

echo "— scripts"
cp -v "$HERE"/scripts/dlhub_*.py "$HERMES_HOME/scripts/"
chmod +x "$HERMES_HOME"/scripts/dlhub_*.py

echo "— skill"
rm -rf "$HERMES_HOME/skills/media/dl-hub"
cp -rv "$HERE/skills/dl-hub" "$HERMES_HOME/skills/media/"

echo "— liste de téléchargements (exemple, si absente)"
if [ ! -f "$HERMES_HOME/dl-hub-wishlist.json" ]; then
    cp -v "$HERE/wishlist.example.json" "$HERMES_HOME/dl-hub-wishlist.json"
else
    echo "   conservée : $HERMES_HOME/dl-hub-wishlist.json"
fi

echo
echo "Reste à faire :"
echo "  1. cp $HERE/variables.example $HERMES_HOME/dl-hub.env puis renseigner les valeurs"
echo "  2. python3 $HERMES_HOME/scripts/dlhub_digest.py  (doit afficher la version du service)"
echo "  3. recréer les tâches planifiées décrites dans crons.json (outil cronjob_manage, no_agent)"
