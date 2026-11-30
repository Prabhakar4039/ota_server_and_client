"""Health check of the staged candidate, BEFORE it is activated.

The candidate has already passed the signature, size and SHA-256 checks, so we know it is
exactly what the publisher signed. This step asks a different question: is it a working
build? A signed release can still be broken (wrong file uploaded, bad build). Catching that
here means the active app is never touched.

For this project the "application" is a key = value config file, so the simulated check is:
  - the file is UTF-8 text,
  - every non-blank, non-comment line is `key = value`,
  - app_name and app_version are present,
  - app_version inside the file equals the version being installed.
On a real device this is where you would boot the new image in a sandbox or a spare A/B slot.
"""

from __future__ import annotations

import re
from pathlib import Path

from ota.client import faults
from ota.client.errors import HealthCheckError

KEY_RE = re.compile(r"[a-z_][a-z0-9_]*")
REQUIRED_KEYS = ("app_name", "app_version")


def check_candidate(path: Path, expected_version: str) -> None:
    try:
        faults.check("health-check")
    except faults.InjectedFault as exc:
        raise HealthCheckError(str(exc)) from None

    values: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for number, raw in enumerate(fh, start=1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                key, sep, value = line.partition("=")
                key = key.strip()
                if not sep or not KEY_RE.fullmatch(key):
                    raise HealthCheckError(f"line {number} is not 'key = value': {line[:60]!r}")
                values[key] = value.strip()
    except UnicodeDecodeError:
        raise HealthCheckError("candidate is not UTF-8 text") from None

    missing = [key for key in REQUIRED_KEYS if not values.get(key)]
    if missing:
        raise HealthCheckError(f"candidate is missing {', '.join(missing)}")
    if values["app_version"] != expected_version:
        raise HealthCheckError(
            f"candidate says app_version {values['app_version']} but the release is {expected_version}"
        )
