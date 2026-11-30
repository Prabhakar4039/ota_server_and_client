"""Talking to the update server: update checks with retry, resumable downloads, reports."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

from ota import __version__
from ota.client import faults
from ota.client.errors import DownloadError, ProtocolError, ServerUnavailableError
from ota.fileutil import CHUNK_SIZE

log = logging.getLogger("ota.client")

# Network problems worth retrying. Anything else (a 404, a bad response) will not fix itself.
_TRANSIENT = (
    requests.ConnectionError,
    requests.Timeout,
    requests.exceptions.ChunkedEncodingError,
    faults.InjectedFault,
)


class _Interrupted(Exception):
    """A download attempt stopped early but the partial file is fine to continue from."""


class UpdateServer:
    def __init__(
        self,
        base_url: str,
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

    def _url(self, path: str) -> str:
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def _wait_before_retry(self, attempt: int, reason: str) -> None:
        delay = self.backoff * 2 ** (attempt - 1)  # exponential backoff: 0.5s, 1s, 2s, ...
        log.warning("%s; retry %d/%d in %.1fs", reason, attempt, self.retries - 1, delay)
        time.sleep(delay)

    # update check -------------------------------------------------------------

    def check(self, device_id: str, current_version: str, channel: str) -> dict:
        params = {"device_id": device_id, "current_version": current_version, "channel": channel}
        last_problem = ""
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.session.get(self._url("/v1/updates"), params=params, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_problem = type(exc).__name__
            else:
                if resp.status_code < 500:
                    return self._parse_check(resp)
                last_problem = f"HTTP {resp.status_code}"
            if attempt < self.retries:
                self._wait_before_retry(attempt, f"update check failed ({last_problem})")
        raise ServerUnavailableError(
            f"cannot reach update server at {self.base_url} after {self.retries} attempt(s) ({last_problem})"
        )

    @staticmethod
    def _parse_check(resp: requests.Response) -> dict:
        if resp.status_code != 200:
            raise ProtocolError(f"server refused the update check: HTTP {resp.status_code} {resp.text[:200]}")
        try:
            body = resp.json()
        except ValueError:
            raise ProtocolError("server response is not JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("update_available"), bool):
            raise ProtocolError("server response is missing 'update_available'")
        return body

    # download -----------------------------------------------------------------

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
        raise DownloadError(
            f"download incomplete after {self.retries} attempt(s): {last_problem}", resumable=True
        )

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
                    f"server's file is {offset + int(declared)} bytes "
                    f"but the signed release is {expected_size} bytes"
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

    # reports ------------------------------------------------------------------

    def report(self, payload: dict) -> bool:
        """Best effort: a failed report is logged, never fatal."""
        try:
            resp = self.session.post(self._url("/v1/reports"), json=payload, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            log.warning("could not send result to server (%s)", type(exc).__name__)
            return False
        if resp.status_code != 201:
            log.warning("server did not accept the result report: HTTP %d", resp.status_code)
            return False
        return True
