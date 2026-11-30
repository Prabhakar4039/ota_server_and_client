"""Release versions in MAJOR.MINOR.PATCH form, compared as numbers (so 1.10.0 > 1.9.0)."""

from __future__ import annotations

import re

Version = tuple[int, int, int]

_VERSION_RE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")

# A device that has never installed anything reports this version.
INITIAL_VERSION = "0.0.0"


def parse_version(text: str) -> Version:
    """Parse "1.4.2" into (1, 4, 2). Raises ValueError for anything else."""
    match = _VERSION_RE.fullmatch(text or "")
    if not match:
        raise ValueError(f"invalid version {text!r}: expected MAJOR.MINOR.PATCH, e.g. 1.4.2")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def is_valid_version(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        parse_version(text)
    except ValueError:
        return False
    return True


def is_newer(candidate: str, current: str) -> bool:
    """True when candidate is strictly newer than current."""
    return parse_version(candidate) > parse_version(current)
