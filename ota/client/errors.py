"""Errors raised while updating. Each one knows which stage of the update it came from,
so the report sent to the server says where things went wrong."""

from __future__ import annotations


class UpdateError(Exception):
    stage = "update"

    def __init__(self, message: str, *, stage: str | None = None) -> None:
        super().__init__(message)
        if stage is not None:
            self.stage = stage


class ServerUnavailableError(UpdateError):
    """The server could not be reached. Nothing on the device was changed."""

    stage = "check"


class ProtocolError(UpdateError):
    """The server answered, but not with a response this client understands."""

    stage = "check"


class DownloadError(UpdateError):
    stage = "download"

    def __init__(self, message: str, *, resumable: bool = False) -> None:
        super().__init__(message)
        # True when the partial file is still good and the next run can continue it.
        self.resumable = resumable


class VerificationError(UpdateError):
    """The offer or the downloaded file failed a signature, version, size or hash check."""

    stage = "verify"


class InstallError(UpdateError):
    stage = "install"


class StateError(UpdateError):
    """The device's own state file is unreadable."""

    stage = "state"
