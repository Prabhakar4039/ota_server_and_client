"""The device's identity: who it is, which tenant and hardware model it is, and its secret.

identity.json is written onto the device at provisioning time (python -m ota.admin provision)
and never changes. The token is sent as 'Authorization: Bearer <token>' on every request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ota.client.errors import ConfigError
from ota.validation import DEVICE_ID_RE, MODEL_RE, TENANT_RE, matches


@dataclass(frozen=True)
class Identity:
    device_id: str
    tenant: str
    hardware_model: str
    token: str

    def __repr__(self) -> str:  # never print the token by accident
        return f"Identity({self.device_id}, {self.tenant}/{self.hardware_model})"


def load_identity(path: Path) -> Identity:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(
            f"device identity {path} not found; provision the device first: "
            "python -m ota.admin provision <device-id> <device-dir>"
        ) from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"device identity {path} is unreadable: {exc}") from None

    if not isinstance(data, dict):
        raise ConfigError(f"device identity {path} must be a JSON object")
    checks = (
        ("device_id", DEVICE_ID_RE),
        ("tenant", TENANT_RE),
        ("hardware_model", MODEL_RE),
    )
    for key, pattern in checks:
        if not matches(pattern, data.get(key)):
            raise ConfigError(f"device identity {path} has a missing or invalid {key}")
    token = data.get("token")
    if not isinstance(token, str) or len(token) < 16:
        raise ConfigError(f"device identity {path} has a missing or invalid token")
    return Identity(data["device_id"], data["tenant"], data["hardware_model"], token)
