"""JDownloader : dépôt atomique d'un ``.crawljob`` et attente de consommation.

JDownloader surveille un dossier (FolderWatch) et consomme les fichiers
``.crawljob`` au format propriétés. Ce module ne parle jamais à l'API de
JDownloader : il écrit le fichier, puis vérifie qu'il a disparu du dossier.

Le conteneur dl-hub ne voit actuellement pas ``/mnt/user`` : la configuration
réelle de ``JD_WATCH_DIR`` reste à faire côté déploiement (voir README).
"""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

POLL_INTERVAL = 0.2


class JDownloaderError(RuntimeError):
    """Erreur de configuration ou d'écriture du ``.crawljob``."""


class JDownloaderNotConsumed(JDownloaderError):
    """Le fichier est resté dans le dossier surveillé au-delà du délai."""


class JDownloaderClient:
    def __init__(
        self,
        watch_dir: str,
        *,
        consume_timeout: float = 60.0,
        poll_interval: float = POLL_INTERVAL,
    ) -> None:
        self.watch_dir = watch_dir.strip()
        self.consume_timeout = max(0.0, float(consume_timeout))
        self.poll_interval = max(0.01, float(poll_interval))

    @property
    def configured(self) -> bool:
        return bool(self.watch_dir)

    def enqueue(self, text: str, package_name: str, comment: str) -> Path:
        """Écrit le ``.crawljob`` (fichier temporaire puis ``os.replace``)."""
        if not self.configured:
            raise JDownloaderError(
                "JD_WATCH_DIR vide : le routage DDL/JDownloader est désactivé"
            )
        directory = Path(self.watch_dir)
        if not directory.is_dir():
            raise JDownloaderError(f"dossier surveillé introuvable : {directory}")

        text = text.strip()
        if not text or "\n" in text:
            raise JDownloaderError("URL DDL vide ou multiligne")
        package_name = _one_line(package_name) or "dl-hub"
        comment = _one_line(comment) or "dl-hub"

        body = (
            f"text={text}\n"
            f"packageName={package_name}\n"
            "autoStart=TRUE\n"
            f"comment={comment}\n"
        )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        filename = f"dlhub-{stamp}-{uuid.uuid4().hex[:8]}.crawljob"
        target = directory / filename

        fd, tmp_name = tempfile.mkstemp(
            dir=directory, prefix=".dlhub-", suffix=".crawljob.tmp"
        )
        try:
            # mkstemp crée en 0600 et os.replace conserve ce mode. JDownloader
            # tourne souvent sous un autre UID (dossier partagé Unraid) : on
            # rend le fichier lisible avant le rename atomique.
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target

    def wait_consumed(self, path: Path, timeout: Optional[float] = None) -> bool:
        """Attend la disparition du fichier ; ``False`` si le délai expire."""
        deadline = time.monotonic() + (self.consume_timeout if timeout is None else timeout)
        while True:
            if not path.exists():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_interval)


def _one_line(value: str) -> str:
    return " ".join((value or "").replace("\r", " ").replace("\n", " ").split())
