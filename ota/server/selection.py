"""Which release (if any) a device should be offered.

Rules, in order:
  1. same tenant AND same hardware model as the device
  2. not revoked
  3. strictly newer than what the device runs (never offer a downgrade)
  4. the device falls inside the release's staged-rollout percentage
Among the releases that pass, the highest version wins.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from ota.server.store import Device, Release
from ota.versions import is_newer, parse_version


def rollout_bucket(device_id: str, version: str) -> int:
    """A stable number 0-99 for this device and release.

    The same device always lands in the same bucket for a given release, so raising a rollout
    from 10% to 50% only adds devices, it never removes one. Including the version means a
    different slice of the fleet goes first for each release.
    """
    digest = hashlib.sha256(f"{device_id}:{version}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100


def in_rollout(device_id: str, release: Release) -> bool:
    return rollout_bucket(device_id, release.version) < release.rollout


def choose_release(releases: Iterable[Release], device: Device, current_version: str) -> Release | None:
    eligible = [
        release
        for release in releases
        if release.tenant == device.tenant
        and release.hardware_model == device.hardware_model
        and not release.revoked
        and is_newer(release.version, current_version)
        and in_rollout(device.device_id, release)
    ]
    return max(eligible, key=lambda release: parse_version(release.version), default=None)
