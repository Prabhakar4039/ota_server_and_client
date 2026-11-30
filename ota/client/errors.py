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


class AuthError(UpdateError):
    """The server rejected this device's credential (401) or its ownership claim (403)."""

    stage = "auth"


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


class HealthCheckError(UpdateError):
    """The staged candidate failed its health check, so it was never activated."""

    stage = "health"


class InstallError(UpdateError):
    stage = "install"


class ConfigError(UpdateError):
    """The device's own files (identity, public key, state) are missing or unreadable."""

    stage = "config"


class StateError(ConfigError):
    stage = "state"
