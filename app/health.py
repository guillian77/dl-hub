"""Vérification qu'un dossier est un vrai point de montage.

Partagée par l'entrypoint (avertissement ou refus au démarrage) et par la sonde
``/readyz`` : un dossier créé dans la couche éphémère du conteneur n'est pas un
point de montage, et les fichiers qu'on y écrit disparaissent au prochain
remplacement du conteneur.

La source de vérité est ``/proc/self/mountinfo`` : chaque montage (volume
Docker, bind mount, tmpfs) y apparaît avec son point de montage exact. Un
simple ``os.path.ismount`` ne suffit pas partout (bind mounts de sous-dossiers
sur certains systèmes de fichiers), et ``findmnt -T`` répond pour un sous-chemin
d'un montage, ce qui masquerait le cas « /watch est un sous-dossier du rootfs ».

Exécutable directement, pour l'entrypoint ::

    python3 -m app.health /watch

Codes de sortie : 0 point de montage, 2 dossier absent, 3 dossier présent mais
non monté. Le message lisible est écrit sur la sortie standard.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

MOUNTINFO = "/proc/self/mountinfo"


def _unescape(field: str) -> str:
    """Décode les séquences octales de mountinfo (\\040 pour l'espace)."""
    out: list[str] = []
    index = 0
    while index < len(field):
        char = field[index]
        if char == "\\" and field[index + 1 : index + 4].isdigit():
            out.append(chr(int(field[index + 1 : index + 4], 8)))
            index += 4
        else:
            out.append(char)
            index += 1
    return "".join(out)


def mount_points() -> set[str]:
    """Points de montage visibles par ce processus (chemins réels)."""
    points: set[str] = set()
    try:
        with open(MOUNTINFO, encoding="utf-8") as handle:
            for line in handle:
                fields = line.split()
                # id parent major:minor root mountpoint options ...
                if len(fields) >= 5:
                    points.add(_unescape(fields[4]))
    except OSError:
        return points
    return points


def is_mount_point(path: str) -> bool:
    """Vrai si ``path`` est exactement un point de montage du processus."""
    if not path:
        return False
    return os.path.realpath(path) in mount_points()


def watch_dir_problem(watch_dir: str) -> Optional[str]:
    """Décrit ce qui empêche le dossier de veille d'être fiable, ou ``None``.

    ``None`` couvre aussi le cas « pas de dossier de veille configuré » : le
    DDL est alors simplement désactivé côté envoi.
    """
    if not watch_dir:
        return None
    if not os.path.isdir(watch_dir):
        return (
            f"dossier de veille absent : {watch_dir} "
            "(montez le FolderWatch JDownloader, ne le laissez pas être créé)"
        )
    if not is_mount_point(watch_dir):
        return (
            f"dossier de veille non monté : {watch_dir} "
            "(les .crawljob seraient écrits dans la couche éphémère du conteneur)"
        )
    return None


def main(argv: Optional[list[str]] = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1 or not arguments[0]:
        print("usage: python -m app.health CHEMIN", file=sys.stderr)
        return 64
    path = arguments[0]
    problem = watch_dir_problem(path)
    if problem is None:
        print(f"point de montage : {os.path.realpath(path)}")
        return 0
    print(problem)
    return 2 if not os.path.isdir(path) else 3


if __name__ == "__main__":  # pragma: no cover - vérifié par subprocess
    sys.exit(main())
