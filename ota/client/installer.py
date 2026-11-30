"""Activating an update: back up, swap, health-check, and undo when needed.

Files in the device folder:
    app.data        the active application file (what the "device" runs)
    app.data.prev   copy of the previous app.data, kept only while an install is in progress
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from ota.client import faults
from ota.client.errors import InstallError
from ota.fileutil import sha256_file

log = logging.getLogger("ota.client")


class Installer:
    def __init__(self, device_dir: Path) -> None:
        self.active = Path(device_dir) / "app.data"
        self.backup = Path(device_dir) / "app.data.prev"

    def discard_backup(self) -> None:
        self.backup.unlink(missing_ok=True)

    def install(self, staged: Path, expected_sha256: str) -> None:
        # 1. Back up the current file. Written as .tmp then renamed, so app.data.prev only
        #    ever exists as a complete copy.
        if self.active.exists():
            tmp = self.backup.with_name(self.backup.name + ".tmp")
            shutil.copy2(self.active, tmp)
            os.replace(tmp, self.backup)
        faults.check("after-backup")

        # 2. The switch-over: one atomic rename. app.data is the old file or the new file,
        #    never a half-written mix.
        os.replace(staged, self.active)
        faults.check("after-swap")

        # 3. Confirm the new version is in place before declaring success.
        self.health_check(expected_sha256)

    def health_check(self, expected_sha256: str) -> None:
        """Here: the active file must be exactly the signed artifact. On a real device this is
        where you would start the new app and wait for it to report healthy."""
        faults.check("health-check")
        if not self.active.is_file():
            raise InstallError("health check failed: app.data is missing")
        if sha256_file(self.active) != expected_sha256:
            raise InstallError("health check failed: app.data does not match the signed release")

    def rollback(self, had_previous: bool) -> None:
        if self.backup.exists():
            os.replace(self.backup, self.active)
            log.warning("rolled back: previous app.data restored")
        elif had_previous:
            # The backup is always written before the swap, so if there is no backup the swap
            # never happened and app.data is still the old version.
            log.warning("rolled back: app.data was never replaced, nothing to restore")
        else:
            # First install on a fresh device: there is no old version to go back to.
            self.active.unlink(missing_ok=True)
            log.warning("rolled back: removed the incomplete first install")
