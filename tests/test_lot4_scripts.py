"""Commandes de documentation et script de sauvegarde (#30, #29).

Vérifie que les commandes affichées par docs/INSTALL.md fonctionnent telles
quelles : ``scripts/backup.sh`` depuis l'hôte avec ``DLHUB_DB_PATH``, contrôle
de l'UID du PID 1 via /proc (``docker exec ... id`` s'exécute en root), et
présence de la procédure de récupération de l'image GHCR publique.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "scripts" / "backup.sh"
INSTALL = ROOT / "docs" / "INSTALL.md"
README = ROOT / "README.md"


def _make_history_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE downloads (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO downloads (name) VALUES ('exemple')")
        conn.commit()
    finally:
        conn.close()


def test_backup_sh_sans_dlhubb_db_path_dit_quoi_renseigner(tmp_path: Path) -> None:
    script_dir = tmp_path / "repo" / "scripts"
    script_dir.mkdir(parents=True)
    (script_dir / "backup.sh").write_bytes(BACKUP.read_bytes())
    (script_dir / "backup.sh").chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k not in {"DLHUB_DB_PATH", "BACKUP_DIR"}}
    result = subprocess.run(
        ["sh", str(script_dir / "backup.sh"), str(tmp_path / "dest")],
        cwd=str(script_dir.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "DLHUB_DB_PATH" in (result.stdout + result.stderr)


def test_backup_sh_fonctionne_avec_dlhubb_db_path(tmp_path: Path) -> None:
    db = tmp_path / "dlhub.db"
    _make_history_db(db)
    dest = tmp_path / "backups"

    env = dict(os.environ)
    env["DLHUB_DB_PATH"] = str(db)
    result = subprocess.run(
        ["sh", str(BACKUP), str(dest)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "integrity_check=ok" in result.stdout
    backups = list(dest.glob("dlhub-*.db"))
    assert len(backups) == 1
    conn = sqlite3.connect(backups[0])
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 1
    finally:
        conn.close()


def test_install_md_commandes_de_verification_corrigees() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert "docker exec dl-hub id" not in text
    assert "docker exec dl-hub cat /proc/1/status" in text
    # La sauvegarde doit être lançable telle quelle, chemin hôte compris.
    assert re.search(r"DLHUB_DB_PATH=\S+ \\\n\s+.*scripts/backup\.sh", text)


def test_install_et_readme_documentent_le_registre_public() -> None:
    image = "ghcr.io/guillian77/dl-hub:latest"
    install = INSTALL.read_text(encoding="utf-8")
    # Le dépôt et le paquet GHCR sont publics : l'image se tire sans login.
    assert image in install
    assert f"docker pull {image}" in install
    assert re.search(r"paquet\s+`ghcr\.io/guillian77/dl-hub`\s+est public", install)
    assert "sans identifiants" in install
    # Aucune instruction d'authentification obligatoire ne doit subsister.
    assert "docker login" not in install
    assert "read:packages" not in install

    readme = README.read_text(encoding="utf-8")
    assert image in readme
    assert f"docker pull {image}" in readme
    assert re.search(r"dépôt et le paquet GHCR sont \*\*publics\*\*", readme)
    assert "docker login" not in readme
