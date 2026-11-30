"""Input formats accepted by the server, the admin tool and the client."""

from __future__ import annotations

import re

DEVICE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
TENANT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
REPORT_ID_RE = re.compile(r"[0-9a-f]{32}")  # uuid4().hex


def matches(pattern: re.Pattern[str], value: object) -> bool:
    """fullmatch that returns False (instead of raising) for non-string values."""
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def is_percent(value: object) -> bool:
    """An int from 0 to 100. bool is rejected even though it is an int subclass."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100
