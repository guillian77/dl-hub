"""Comportement de docker/entrypoint.sh (#27, #28).

Les binaires privilégiés sont remplacés par des factices (``id``, ``gosu``,
``chown``, ``usermod``...) : le test vérifie les décisions prises (chown
récursif borné au dossier de données, contrôle du fichier .db, avertissement ou
refus quand le dossier de veille n'est pas monté), pas l'effet du chown, qui
exige root. L'entrypoint lui-même reste du POSIX sh, validé par ``sh -n`` dans
``test_lot4_config.py``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _entrypoint_harness(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """Prépare un PATH factice et renvoie (env, chown_log, gosu_log)."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    _write_executable(
        stubs / "id",
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "-u") echo 0 ;;\n'
        '  "-g dlhub") echo 1000 ;;\n'
        '  "-u dlhub") echo 1000 ;;\n'
        '  *) exec /usr/bin/id "$@" ;;\n'
        "esac\n",
    )
    _write_executable(
        stubs / "gosu",
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "${GOSU_LOG:-/dev/null}"\n'
        'if [ "$2" = "test" ]; then exit 0; fi\n'
        "shift 2\n"
        'exec "$@"\n',
    )
    _write_executable(
        stubs / "chown",
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "${CHOWN_LOG:-/dev/null}"\n',
    )
    for name in ("usermod", "groupmod", "groupadd"):
        _write_executable(stubs / name, "#!/bin/sh\nexit 0\n")
    # Le vrai interpréteur pour `python3 -m app.health`.
    _write_executable(stubs / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')

    chown_log = tmp_path / "chown.log"
    gosu_log = tmp_path / "gosu.log"
    env = {
        "PATH": f"{stubs}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "PUID": "99",
        "PGID": "100",
        "CHOWN_LOG": str(chown_log),
        "GOSU_LOG": str(gosu_log),
        "HOME": str(tmp_path),
    }
    return env, chown_log, gosu_log


def _run_entrypoint(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(ENTRYPOINT), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_entrypoint_chown_recursif_sur_la_base_seulement(tmp_path: Path) -> None:
    data = tmp_path / "data"
    watch = tmp_path / "watch"
    data.mkdir()
    watch.mkdir()
    (data / "dlhub.db").write_bytes(b"")
    (data / "dlhub.db-wal").write_bytes(b"")

    env, chown_log, gosu_log = _entrypoint_harness(tmp_path)
    env["DLHUB_DB_PATH"] = str(data / "dlhub.db")
    env["JD_WATCH_DIR"] = str(watch)

    result = _run_entrypoint(env, "true")
    assert result.returncode == 0, result.stdout + result.stderr

    calls = chown_log.read_text(encoding="utf-8").splitlines()
    # La base et ses journaux suivent le PUID : chown récursif borné à /data.
    assert f"-R 99:100 {data}" in calls
    # Le dossier de veille peut contenir les fichiers d'un autre UID : dossier seul.
    assert f"99:100 {watch}" in calls
    assert f"-R 99:100 {watch}" not in calls
    # Le fichier de base lui-même est contrôlé en écriture, pas seulement le dossier.
    gosu_calls = gosu_log.read_text(encoding="utf-8").splitlines()
    assert any(line.endswith(f"test -w {data / 'dlhub.db'}") for line in gosu_calls)


def test_entrypoint_avertit_quand_le_dossier_de_veille_n_est_pas_monte(tmp_path: Path) -> None:
    data = tmp_path / "data"
    watch = tmp_path / "watch"
    data.mkdir()
    watch.mkdir()

    env, _, _ = _entrypoint_harness(tmp_path)
    env["DLHUB_DB_PATH"] = str(data / "dlhub.db")
    env["JD_WATCH_DIR"] = str(watch)

    result = _run_entrypoint(env, "true")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "non monté" in result.stdout
    assert str(watch) in result.stdout


def test_entrypoint_refuse_avec_jd_watch_strict(tmp_path: Path) -> None:
    data = tmp_path / "data"
    watch = tmp_path / "watch"
    data.mkdir()
    watch.mkdir()

    env, _, _ = _entrypoint_harness(tmp_path)
    env["DLHUB_DB_PATH"] = str(data / "dlhub.db")
    env["JD_WATCH_DIR"] = str(watch)
    env["JD_WATCH_STRICT"] = "1"

    result = _run_entrypoint(env, "true")
    assert result.returncode != 0
    assert "non monté" in result.stdout
    assert "JD_WATCH_STRICT" in result.stdout


def test_entrypoint_ne_cree_pas_un_watch_absent(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    watch = tmp_path / "watch-absent"

    env, _, _ = _entrypoint_harness(tmp_path)
    env["DLHUB_DB_PATH"] = str(data / "dlhub.db")
    env["JD_WATCH_DIR"] = str(watch)

    result = _run_entrypoint(env, "true")
    assert result.returncode == 0, result.stdout + result.stderr
    # Créer le dossier dans la couche éphémère masquerait l'erreur de montage.
    assert not watch.exists()
    assert "absent" in result.stdout


