"""Fault injection, so tests and reviewers can trigger each failure path on purpose.

Set the OTA_FAULT environment variable to one of the points below:

    download-interrupt   connection drops after the first chunk of the download
    health-check         the staged candidate fails its pre-activation health check
    after-backup         activation fails after the backup is made, before the swap
    after-swap           activation fails right after the new file is swapped in
    crash-after-swap     the process dies right after the swap (simulates power loss)
    report-send          sending the status report fails (it is queued and retried next run)

Each fault fires once per process, so a retry inside the same run can succeed. With
OTA_FAULT unset (the normal case) every check() call does nothing.
"""

from __future__ import annotations

import os

ENV_VAR = "OTA_FAULT"
CRASH_EXIT_CODE = 99

_fired: set[str] = set()


class InjectedFault(Exception):
    pass


def check(point: str) -> None:
    wanted = os.environ.get(ENV_VAR, "")
    if not wanted:
        return
    if wanted == f"crash-{point}":
        os._exit(CRASH_EXIT_CODE)  # no cleanup, no finally blocks: like pulling the power
    if wanted == point and point not in _fired:
        _fired.add(point)
        raise InjectedFault(f"injected fault at '{point}'")


def reset() -> None:
    _fired.clear()
