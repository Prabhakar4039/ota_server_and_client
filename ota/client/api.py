"""Talking to the update server: authenticated update checks with retry, resumable
downloads, and status reports."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

from ota import __version__
from ota.client import faults
from ota.client.errors import AuthError, DownloadError, ProtocolError, ServerUnavailableError
from ota.fileutil import CHUNK_SIZE

log = logging.getLogger("ota.client")

# Network problems worth retrying. Anything else (a 404, a bad response) will not fix itself.
_TRANSIENT = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
    faults.InjectedFault,
)

# What happened to a status report.
SENT = "sent"  # the server stored it (or already had it)
RETRY = "retry"  # keep it and send again next run
REJECTED = "rejected"  # the server says it is malformed; sending it again cannot help


class _Interrupted(Exception):
    """A download attempt stopped early but the partial file is fine to continue from."""


class UpdateServer:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        retries: int = 3,
        backoff: float = 0.5,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = max(1, retries)
        self.backoff = backoff
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = f"ota-client/{__version__}"
        self.session.headers["Authorization"] = f"Bearer {token}"

    def _url(self, path: str) -> str:
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def _wait_before_retry(self, attempt: int, reason: str) -> None:
        delay = self.backoff * 2 ** (attempt - 1)  # exponential backoff: 0.5s, 1s, 2s, ...
        log.warning("%s; retry %d/%d in %.1fs", reason, attempt, self.retries - 1, delay)
        time.sleep(delay)

    # update check -------------------------------------------------------------------------

    def next_update(self, device_id: str, current_version: str) -> dict | None:
        """The offer for this device, or None when there is nothing newer (HTTP 204)."""
        params = {"device_id": device_id, "current_version": current_version}
        last_problem = ""
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.session.get(self._url("/device/next"), params=params, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_problem = type(exc).__name__
            else:
                if resp.status_code < 500:
                    return self._parse_next(resp)
                last_problem = f"HTTP {resp.status_code}"
            if attempt < self.retries:
                self._wait_before_retry(attempt, f"update check failed ({last_problem})")
        raise ServerUnavailableError(
            f"cannot reach update server at {self.base_url} after {self.retries} attempt(s) ({last_problem})"
        )

    @staticmethod
    def _parse_next(resp: requests.Response) -> dict | None:
        if resp.status_code == 204:
            return None
        if resp.status_code == 401:
            raise AuthError("server rejected this device's token (HTTP 401)")
        if resp.status_code == 403:
            raise AuthError("server says this token belongs to a different device (HTTP 403)")
        if resp.status_code != 200:
            raise ProtocolError(f"server refused the update check: HTTP {resp.status_code} {resp.text[:200]}")
        try:
            body = resp.json()
        except ValueError:
            raise ProtocolError("server response is not JSON") from None
        if not isinstance(body, dict) or "manifest" not in body:
            raise ProtocolError("server response has no manifest")
        return body

    # download -----------------------------------------------------------------------------

    def download(self, path: str, dest: Path, expected_size: int) -> None:
        """Download into dest, continuing from whatever part of dest already exists.

        Retries transient failures. If every attempt fails, the partial file is kept and
        DownloadError(resumable=True) is raised, so the next run continues where this stopped.
        """
        url = self._url(path)
        last_problem = ""
        for attempt in range(1, self.retries + 1):
            offset = dest.stat().st_size if dest.exists() else 0
            if offset > expected_size:
                log.warning("partial file is bigger than the release; starting over")
                dest.unlink()
                offset = 0
            if offset == expected_size:
                log.info("download already complete (%d bytes)", offset)
                return
            try:
                self._download_once(url, dest, offset, expected_size)
                return
            except (*_TRANSIENT, _Interrupted) as exc:
                last_problem = str(exc) or type(exc).__name__
            if attempt < self.retries:
                self._wait_before_retry(attempt, f"download interrupted ({last_problem})")
        raise DownloadError(f"download incomplete after {self.retries} attempt(s): {last_problem}", resumable=True)

    def _download_once(self, url: str, dest: Path, offset: int, expected_size: int) -> None:
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        with self.session.get(url, headers=headers, stream=True, timeout=self.timeout) as resp:
            if resp.status_code == 206 and offset:
                content_range = resp.headers.get("Content-Range", "")
                if not content_range.startswith(f"bytes {offset}-"):
                    raise DownloadError(f"server sent the wrong byte range: {content_range!r}")
                log.info("resuming download at byte %d of %d", offset, expected_size)
                mode = "ab"
            elif resp.status_code == 200:
                if offset:
                    log.info("server ignored the resume request; downloading from the start")
                offset = 0
                mode = "wb"
            elif resp.status_code == 416:
                dest.unlink(missing_ok=True)
                raise _Interrupted("server rejected the resume range; starting over")
            elif resp.status_code >= 500:
                raise _Interrupted(f"HTTP {resp.status_code}")
            else:
                raise DownloadError(f"artifact download failed: HTTP {resp.status_code}")

            # If the server announces a different total than the signed size, it holds the wrong
            # file. Retrying cannot fix that, so fail now instead of resuming forever
            # (see docs/DEBUG_LOG.md, entry 2).
            declared = resp.headers.get("Content-Length")
            if declared is not None and declared.isdigit() and offset + int(declared) != expected_size:
                raise DownloadError(
                    f"server's file is {offset + int(declared)} bytes but the signed release is {expected_size} bytes"
                )

            received = offset
            with open(dest, mode) as fh:
                for chunk in resp.iter_content(CHUNK_SIZE):
                    received += len(chunk)
                    if received > expected_size:
                        # Never write more than the signed size: protects the disk from a
                        # server that streams forever.
                        raise DownloadError("server sent more data than the signed release size")
                    fh.write(chunk)
                    faults.check("download-interrupt")

        if received < expected_size:
            raise _Interrupted(f"connection closed after {received} of {expected_size} bytes")

    # status reports -----------------------------------------------------------------------

    def send_status(self, report: dict) -> str:
        """One attempt. Returns SENT, RETRY or REJECTED; never raises."""
        try:
            faults.check("report-send")
            resp = self.session.post(self._url("/device/status"), json=report, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout, faults.InjectedFault) as exc:
            log.warning("could not send status report (%s)", str(exc) or type(exc).__name__)
            return RETRY
        if resp.status_code in (200, 201):
            return SENT
        if resp.status_code in (401, 403) or resp.status_code >= 500:
            log.warning("server did not accept the status report: HTTP %d", resp.status_code)
            return RETRY
        log.error("server rejected a status report as invalid: HTTP %d %s", resp.status_code, resp.text[:200])
        return REJECTED
