"""The update flow:

    recover -> send queued reports -> check -> validate -> download -> verify
            -> health-check the candidate -> activate -> report

The one rule every path follows: whatever fails, the device ends up running either the old
version or the new version, complete and verified. Never something in between.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ota.client.api import REJECTED, RETRY, UpdateServer
from ota.client.errors import (
    DownloadError,
    InstallError,
    UpdateError,
    VerificationError,
)
from ota.client.faults import InjectedFault
from ota.client.health import check_candidate
from ota.client.identity import Identity
from ota.client.installer import Installer
from ota.client.state import DeviceState, StateFile
from ota.fileutil import sha256_file
from ota.signing import MANIFEST_FIELDS, verify_manifest
from ota.validation import SHA256_RE, matches
from ota.versions import is_newer, is_valid_version

log = logging.getLogger("ota.client")

DEFAULT_MAX_SIZE = 100 * 1024 * 1024  # refuse any release bigger than 100 MiB
MAX_OUTBOX = 100  # oldest unsent reports are dropped beyond this


class Outcome(str, Enum):
    UP_TO_DATE = "up_to_date"
    UPDATED = "updated"
    FAILED = "failed"  # nothing was changed on the device
    ROLLED_BACK = "rolled_back"  # activation started, failed, and was undone

    @property
    def report_status(self) -> str:
        return {"updated": "success", "failed": "failed", "rolled_back": "rolled_back"}[self.value]


@dataclass
class UpdateResult:
    outcome: Outcome
    from_version: str
    to_version: str | None = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome in (Outcome.UP_TO_DATE, Outcome.UPDATED)


class Updater:
    def __init__(
        self,
        device_dir: Path,
        server: UpdateServer,
        public_key: Ed25519PublicKey,
        identity: Identity,
        *,
        max_size: int = DEFAULT_MAX_SIZE,
    ) -> None:
        self.device_dir = Path(device_dir)
        self.staging_dir = self.device_dir / "staging"
        self.state_file = StateFile(self.device_dir / "state.json")
        self.installer = Installer(self.device_dir)
        self.server = server
        self.public_key = public_key
        self.identity = identity
        self.max_size = max_size

    # main flow ------------------------------------------------------------------------

    def run(self) -> UpdateResult:
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.recover()

        state = self.state_file.load()
        if state.outbox:
            log.info("%d status report(s) waiting from earlier runs; sending", len(state.outbox))
            self._flush_outbox(state)

        current = state.version
        log.info(
            "device %s (%s/%s) runs %s; checking for updates",
            self.identity.device_id,
            self.identity.tenant,
            self.identity.hardware_model,
            current,
        )
        offer = self.server.next_update(self.identity.device_id, current)
        if offer is None:
            self._clear_staging()
            if state.pending is not None:
                state.pending = None
                self.state_file.save(state)
            log.info("already up to date")
            return UpdateResult(Outcome.UP_TO_DATE, current, message="already up to date")

        try:
            manifest = self.validate_offer(offer, current)
        except VerificationError as exc:
            offered = offer.get("manifest")
            target = offered.get("version") if isinstance(offered, dict) else None
            return self._finish(state, Outcome.FAILED, current, target, exc)

        target = manifest["version"]
        part = self.staging_dir / f"{manifest['sha256']}.part"
        self._clear_staging(keep=part)  # drop leftovers from any other release

        state.pending = {"version": target, "sha256": manifest["sha256"], "phase": "downloading"}
        self.state_file.save(state)
        log.info("update available: %s -> %s (%d bytes)", current, target, manifest["size"])

        try:
            self._check_disk_space(manifest["size"])
            self.server.download(offer["download_url"], part, manifest["size"])
            self._verify_file(part, manifest)
            check_candidate(part, target)  # health check BEFORE activation
            log.info("candidate passed its health check")
        except DownloadError as exc:
            if not exc.resumable:
                part.unlink(missing_ok=True)
                state.pending = None
            return self._finish(state, Outcome.FAILED, current, target, exc)
        except UpdateError as exc:  # verification, health check, disk space
            part.unlink(missing_ok=True)
            state.pending = None
            return self._finish(state, Outcome.FAILED, current, target, exc)

        return self._activate(state, part, manifest)

    def _activate(self, state: DeviceState, part: Path, manifest: dict) -> UpdateResult:
        current, target = state.version, manifest["version"]
        had_previous = self.installer.active.exists()

        # Remove any old backup BEFORE journaling "installing", so during the install a backup
        # can only be the one made by this install.
        self.installer.discard_backup()
        state.pending = {
            "version": target,
            "sha256": manifest["sha256"],
            "phase": "installing",
            "had_previous": had_previous,
        }
        self.state_file.save(state)

        log.info("activating %s", target)
        try:
            self.installer.install(part, manifest["sha256"])
        except (InstallError, InjectedFault, OSError) as exc:
            log.error("activation failed: %s", exc)
            self.installer.rollback(had_previous)
            part.unlink(missing_ok=True)
            state.pending = None
            error = exc if isinstance(exc, UpdateError) else InstallError(str(exc))
            return self._finish(state, Outcome.ROLLED_BACK, current, target, error)

        # Commit: from this write on, the new version is official.
        state.previous_version = current
        state.version = target
        state.pending = None
        result = self._finish(state, Outcome.UPDATED, current, target)
        self.installer.discard_backup()
        return result

    def recover(self) -> None:
        """Repair what a crash or power cut left behind."""
        state = self.state_file.load()
        pending = state.pending
        if not pending:
            return
        if pending.get("phase") == "downloading":
            part = self.staging_dir / f"{pending.get('sha256')}.part"
            if part.exists():
                log.info(
                    "found %d bytes of an unfinished download of %s; will resume if still offered",
                    part.stat().st_size,
                    pending.get("version"),
                )
            else:
                log.info("previous download of %s did not finish; will retry", pending.get("version"))
            return

        target = pending.get("version")
        log.warning("previous install of %s was interrupted; rolling back to %s", target, state.version)
        self.installer.rollback(bool(pending.get("had_previous")))
        state.pending = None
        self._clear_staging()
        self._finish(
            state,
            Outcome.ROLLED_BACK,
            state.version,
            target,
            InstallError("install was interrupted (crash or power loss)", stage="recovery"),
        )

    # checks ---------------------------------------------------------------------------

    def validate_offer(self, offer: dict, current: str) -> dict:
        manifest = offer.get("manifest")
        signature = offer.get("signature")
        url = offer.get("download_url")

        if not isinstance(manifest, dict) or set(manifest) != set(MANIFEST_FIELDS):
            raise VerificationError("manifest is missing or has unexpected fields")
        if not isinstance(signature, str) or not verify_manifest(manifest, signature, self.public_key):
            raise VerificationError("manifest signature is invalid; this release was not signed by the publisher")

        # The fields are now known to come from the publisher, but still check they fit us.
        version, sha256, size = manifest["version"], manifest["sha256"], manifest["size"]
        if not is_valid_version(version):
            raise VerificationError(f"manifest version {version!r} is invalid")
        if (manifest["tenant"], manifest["hardware_model"]) != (self.identity.tenant, self.identity.hardware_model):
            raise VerificationError(
                f"release is for {manifest['tenant']}/{manifest['hardware_model']}, "
                f"this device is {self.identity.tenant}/{self.identity.hardware_model}"
            )
        if not is_newer(version, current):
            raise VerificationError(f"refusing {version}: not newer than installed {current} (downgrade protection)")
        if not matches(SHA256_RE, sha256):
            raise VerificationError("manifest sha256 is invalid")
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= self.max_size:
            raise VerificationError(f"release size {size!r} is outside 1..{self.max_size} bytes")
        if not isinstance(url, str) or not url.startswith("/") or url.startswith("//"):
            raise VerificationError("download_url must be a path on the update server")
        return manifest

    def _verify_file(self, path: Path, manifest: dict) -> None:
        size = path.stat().st_size
        if size != manifest["size"]:
            raise VerificationError(f"downloaded {size} bytes, release is {manifest['size']} bytes")
        actual = sha256_file(path)
        if actual != manifest["sha256"]:
            raise VerificationError(f"sha256 mismatch: expected {manifest['sha256'][:16]}..., got {actual[:16]}...")
        log.info("verified size and sha256")

    def _check_disk_space(self, size: int) -> None:
        # Room for the new file plus the backup copy of the current one.
        needed = size + (self.installer.active.stat().st_size if self.installer.active.exists() else 0)
        free = shutil.disk_usage(self.device_dir).free
        if free < needed:
            raise UpdateError(f"not enough disk space: need {needed} bytes, {free} free", stage="precheck")

    # reports and helpers --------------------------------------------------------------

    def _clear_staging(self, keep: Path | None = None) -> None:
        for leftover in self.staging_dir.glob("*"):
            if leftover != keep and leftover.is_file():
                log.info("removing leftover staging file %s", leftover.name)
                leftover.unlink()

    def _finish(
        self,
        state: DeviceState,
        outcome: Outcome,
        from_version: str,
        to_version: str | None,
        error: UpdateError | None = None,
    ) -> UpdateResult:
        message = str(error) if error else f"updated {from_version} -> {to_version}"
        stage = error.stage if error else ""
        state.last_result = {
            "outcome": outcome.value,
            "from_version": from_version,
            "to_version": to_version,
            "stage": stage,
            "error": str(error) if error else "",
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if is_valid_version(to_version):
            # Queue first, then send. If the send fails, the report survives in state.json and
            # goes out on the next run; the report_id lets the server ignore a repeat.
            state.outbox.append(
                {
                    "report_id": uuid.uuid4().hex,
                    "device_id": self.identity.device_id,
                    "from_version": from_version,
                    "to_version": to_version,
                    "installed_version": state.version,
                    "status": outcome.report_status,
                    "stage": stage,
                    "error": str(error) if error else "",
                }
            )
            del state.outbox[:-MAX_OUTBOX]
        self.state_file.save(state)

        if outcome is Outcome.UPDATED:
            log.info("%s", message)
        else:
            log.error("update %s at stage '%s': %s", outcome.value.replace("_", " "), stage, message)

        self._flush_outbox(state)
        return UpdateResult(outcome, from_version, to_version, message)

    def _flush_outbox(self, state: DeviceState) -> None:
        """Send queued reports oldest first; stop at the first one the server cannot take."""
        sent = 0
        while state.outbox:
            result = self.server.send_status(state.outbox[0])
            if result == RETRY:
                log.warning("%d status report(s) kept for the next run", len(state.outbox))
                break
            state.outbox.pop(0)
            self.state_file.save(state)
            if result != REJECTED:
                sent += 1
        if sent:
            log.info("delivered %d status report(s) to the server", sent)
