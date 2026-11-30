"""Persistence across a real server restart: the server process is stopped and started again
on the same data directory, and everything a device reported must still be there."""

import contextlib
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

from ota import admin
from ota.client import cli
from tests.conftest import MODEL, REPO_ROOT, TENANT, bearer, content_for

_LISTENING_RE = re.compile(r"listening on http://127\.0\.0\.1:(\d+)")


class ServerProcess:
    def __init__(self, data_dir: Path, port: int = 0) -> None:
        self.data_dir = Path(data_dir)
        self.requested_port = port
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.proc: subprocess.Popen | None = None
        self._stack = contextlib.ExitStack()
        self.log_path = self.data_dir.parent / "server-process.log"

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        offset = self.log_path.stat().st_size if self.log_path.exists() else 0
        log_fh = self._stack.enter_context(self.log_path.open("a", encoding="utf-8"))
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "ota.server", "--port", str(self.requested_port), "--data-dir", str(self.data_dir)],
            cwd=REPO_ROOT,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )
        session = self._stack.enter_context(requests.Session())
        session.trust_env = False
        deadline = time.monotonic() + 30
        last_error = "waiting for server listen log"
        bound = self.requested_port != 0
        while time.monotonic() < deadline:
            if (code := self.proc.poll()) is not None:
                self.stop()
                output = self.log_path.read_text(encoding="utf-8", errors="replace").strip()
                raise RuntimeError(f"server exited early with code {code}:\n{output}")
            if not bound:
                new_log = self.log_path.read_bytes()[offset:].decode("utf-8", errors="replace")
                if match := _LISTENING_RE.search(new_log):
                    self.port = int(match.group(1))
                    self.url = f"http://127.0.0.1:{self.port}"
                    bound = True
            if bound:
                try:
                    resp = session.get(f"{self.url}/healthz", timeout=2)
                    if resp.ok:
                        return
                    last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                except requests.RequestException as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.1)
        self.stop()
        output = self.log_path.read_text(encoding="utf-8", errors="replace").strip()
        raise RuntimeError(f"server did not start ({last_error}):\n{output}")

    def stop(self) -> None:
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            self.proc = None
            self._stack.close()


def test_everything_survives_a_server_restart(tmp_path, keys):
    data_dir = tmp_path / "var"
    server = ServerProcess(data_dir)
    server.start()
    try:
        source = tmp_path / "app.txt"
        target = ["--tenant", TENANT, "--model", MODEL, "--key", str(keys.private)]

        def admin_cli(*args):
            return admin.main(["--server", server.url, "--data-dir", str(data_dir), *args])

        def update():
            return cli.main(
                ["update", "--server", server.url, "--device-dir", str(tmp_path / "device"), "--backoff", "0"]
            )

        for version in ("1.0.0", "1.1.0"):
            source.write_bytes(content_for(version))
            assert admin_cli("publish", version, str(source), *target) == 0
        assert admin_cli("provision", "device-001", str(tmp_path / "device"), "--public-key", str(keys.public)) == 0
        assert update() == 0

        admin_headers = bearer((data_dir / "credentials" / "admin.token").read_text().strip())

        def snapshot():
            devices = {d["device_id"]: d for d in requests.get(f"{server.url}/devices", headers=admin_headers).json()}
            releases = requests.get(f"{server.url}/releases", headers=admin_headers).json()
            reports = requests.get(f"{server.url}/reports", headers=admin_headers).json()
            return devices, releases, reports

        before = snapshot()
        assert before[0]["device-001"]["current_version"] == "1.1.0"
        assert before[0]["device-001"]["last_status"] == "success"

        server.stop()
        server.start()  # same data dir, new process

        after = snapshot()
        assert after == before  # devices (with reported versions), releases and reports unchanged
        assert len(after[0]) == 3  # not re-seeded

        # The same credentials still work, the device is still up to date, and a published
        # version is still immutable.
        assert update() == 0
        devices_now = snapshot()[0]
        assert devices_now["device-001"]["current_version"] == "1.1.0"
        assert admin_cli("publish", "1.1.0", str(source), *target) == 1
    finally:
        server.stop()
