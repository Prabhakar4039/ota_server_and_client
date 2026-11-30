"""Input formats accepted by the server, the admin tool and the client."""

from __future__ import annotations

import re

DEVICE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
CHANNEL_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

DEFAULT_CHANNEL = "stable"


def matches(pattern: re.Pattern[str], value: object) -> bool:
    """fullmatch that returns False (instead of raising) for non-string values."""
    return isinstance(value, str) and pattern.fullmatch(value) is not None
