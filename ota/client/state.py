"""The device's state file (state.json), which doubles as a small journal and outbox.

Before each risky step the client writes what it is about to do into "pending". If the
process dies, the next run reads "pending" and knows how to get back to a safe state:

    pending = None                          nothing in progress
    pending.phase = "downloading"           a partial download may exist; safe to resume
    pending.phase = "installing"            the swap may have happened; roll back on start

"outbox" holds status reports the server has not acknowledged yet. They are sent again, in
order, at the start of every run until the server confirms them.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ota.client.errors import StateError
from ota.fileutil import write_json_atomic
from ota.versions import INITIAL_VERSION, is_valid_version


@dataclass
class DeviceState:
    version: str = INITIAL_VERSION
    previous_version: str | None = None
    pending: dict | None = None
    last_result: dict | None = None
    outbox: list[dict] = field(default_factory=list)


class StateFile:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> DeviceState:
        if not self.path.exists():
            return DeviceState()
        try:
            state = DeviceState(**json.loads(self.path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
            raise StateError(f"state file {self.path} is unreadable: {exc}") from exc
        if not is_valid_version(state.version) or not isinstance(state.outbox, list):
            raise StateError(f"state file {self.path} has invalid contents")
        return state

    def save(self, state: DeviceState) -> None:
        write_json_atomic(self.path, asdict(state))
