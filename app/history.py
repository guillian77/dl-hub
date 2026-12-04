"""Historique SQLite des téléchargements, avec dédoublonnage."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Optional

from app.models import utc_now

# Seuls ces statuts prouvent qu'un envoi a abouti. ``failed`` reste rejouable.
SUCCESS_STATUSES = ("added", "completed")

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    added_at TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_downloads_hash ON downloads(hash);
"""


class DuplicateDownload(Exception):
    def __init__(self, existing: dict[str, Any]) -> None:
        self.existing = existing
        super().__init__(f"déjà téléchargé le {existing.get('added_at')}")


class History:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL" if self.db_path != ":memory:" else "PRAGMA foreign_keys=ON")
        return conn

    def get_by_hash(self, key: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM downloads WHERE hash = ?", (key,)).fetchone()
        return dict(row) if row else None

    def has_duplicate(self, key: str) -> Optional[dict[str, Any]]:
        """Doublon = ligne réellement aboutie ; un échec reste rejouable."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM downloads WHERE hash = ? AND status IN (?, ?)",
                (key, *SUCCESS_STATUSES),
            ).fetchone()
        return dict(row) if row else None

    def record(
        self,
        *,
        hash: str,
        title: str,
        source: str,
        kind: str,
        target: str,
        status: str = "added",
    ) -> dict[str, Any]:
        added_at = utc_now()
        try:
            with self._connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO downloads(hash, title, source, kind, target, added_at, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (hash, title, source, kind, target, added_at, status),
                )
                row_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            existing = self.get_by_hash(hash)
            if existing is None:
                raise
            if existing["status"] in SUCCESS_STATUSES:
                raise DuplicateDownload(existing) from exc
            # L'ancienne ligne est un échec : elle ne bloque pas le retry, on
            # la remplace par l'issue réelle du nouvel essai.
            with self._connect() as conn:
                conn.execute(
                    "UPDATE downloads SET title = ?, source = ?, kind = ?, target = ?, "
                    "added_at = ?, status = ? WHERE hash = ?",
                    (title, source, kind, target, added_at, status, hash),
                )
                row_id = existing["id"]
        return {
            "id": row_id,
            "hash": hash,
            "title": title,
            "source": source,
            "kind": kind,
            "target": target,
            "added_at": added_at,
            "status": status,
        }

    def list(self, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM downloads ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
