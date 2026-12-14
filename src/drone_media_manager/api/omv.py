"""Mac SMB connection and read-only discovery of editorial handoffs."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from drone_media_manager.db.models.catalog import ManifestImport
from drone_media_manager.db.models.ingest import Trip


class OmvConnection:
    def __init__(self, root: Path, host: str | None) -> None:
        self.root = root
        self.volume = (
            Path(*root.parts[:3])
            if sys.platform == "darwin"
            and root.parts[:2] == ("/", "Volumes")
            and len(root.parts) >= 3
            else None
        )
        self.url = None
        if (
            self.volume
            and host
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host)
        ):
            self.url = f"smb://{host}/{quote(self.volume.name, safe='')}"
        self.lock = Lock()
        self.message = ""

    def available(self) -> bool:
        try:
            if self.volume and not self.volume.is_mount():
                return False
            with os.scandir(self.root) as entries:
                next(entries, None)
            return True
        except OSError:
            return False

    def reconnect(self) -> None:
        if not self.url or not self.lock.acquire(blocking=False):
            return
        self.message = ""
        Thread(target=self._connect, daemon=True).start()

    def _connect(self) -> None:
        try:
            if self.available():
                return
            if self.volume and self.volume.is_mount():
                self.message = (
                    "Volume montado. Confira a pasta DMM_OMV_ROOT e as permissões."
                )
                return
            assert self.url
            subprocess.run(
                ["/usr/bin/open", "-g", self.url],
                check=True,
                timeout=10,
                capture_output=True,
            )
            for _ in range(30):
                if self.available():
                    return
                sleep(1)
            self.message = "Confira a rede e o pedido de acesso no Finder do Mac."
        except (OSError, subprocess.SubprocessError):
            self.message = (
                "O Mac não conseguiu abrir o compartilhamento. Confira o Finder."
            )
        finally:
            self.lock.release()


def pending_manifests(root: Path, session: Session) -> list[dict[str, str]]:
    latest: dict[str, tuple[str, str]] = {}
    rows = session.execute(
        select(Trip.slug, ManifestImport.manifest_sha256, ManifestImport.status)
        .join(ManifestImport, ManifestImport.trip_id == Trip.id)
        .order_by(ManifestImport.imported_at.desc(), ManifestImport.id.desc())
    )
    for slug, digest, status in rows:
        latest.setdefault(slug, (digest, status))
    trips = []
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not re.fullmatch(
            r"[a-z0-9]+(-[a-z0-9]+)*", folder.name
        ):
            continue
        path = folder / "MANIFESTO.json"
        if path.is_symlink() or not path.is_file():
            continue
        previous = latest.get(folder.name)
        state = "new"
        if previous:
            with path.open("rb") as file:
                current = hashlib.file_digest(file, "sha256").hexdigest()
            state = (
                "updated"
                if current != previous[0]
                else ("imported" if previous[1] == "IMPORTED" else "partial")
            )
        trips.append({"slug": folder.name, "state": state})
    return trips
