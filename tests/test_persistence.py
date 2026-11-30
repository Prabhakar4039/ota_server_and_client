"""Persistence across a real server restart: the server process is stopped and started again
on the same data directory, and everything a device reported must still be there."""

import itertools
import string
import subprocess
import sys
import time

import requests

from ota import admin
from ota.client import cli
from ota.server.selection import in_rollout
from ota.server.store import Store
from tests.conftest import MODEL, REPO_ROOT, TENANT, bearer, content_for, unused_port


class ServerProcess:
    def __init__(self, data_dir, port):
        self.data_dir = data_dir
        self.url = f"http://127.0.0.1:{port}"
        self.port = port
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "ota.server", "--port", str(self.port), "--data-dir", str(self.data_dir)],
            cwd=REPO_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if requests.get(f"{self.url}/healthz", timeout=1).ok:
                    return
            except requests.ConnectionError:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)


def test_everything_survives_a_server_restart(tmp_path, keys):
    data_dir = tmp_path / "var"
    server = ServerProcess(data_dir, unused_port())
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


def test_rollout_membership_is_unchanged_after_a_real_server_restart(tmp_path, keys):
    """The persisted rollout and deterministic device cohort must survive a new process."""
    data_dir = tmp_path / "var-rollout"
    server = ServerProcess(data_dir, unused_port())
    server.start()
    try:
        source = tmp_path / "rollout-app.txt"
        source.write_bytes(content_for("1.1.0"))
        assert admin.main(
            [
                "--server", server.url,
                "--data-dir", str(data_dir),
                "publish", "1.1.0", str(source),
                "--tenant", TENANT, "--model", MODEL,
                "--rollout", "25", "--key", str(keys.private),
            ]
        ) == 0

        # Exercise both numeric-style and alphabetic identifiers in the same cohort. This
        # catches accidental assumptions that IDs are numeric or share a fixed format.
        numeric_ids = [f"device-{index:04d}" for index in range(1000)]
        alphabetic_ids = [
            "".join(letters)
            for letters in itertools.product(string.ascii_lowercase[:10], repeat=3)
        ]
        device_ids = numeric_ids + alphabetic_ids
        assert len(set(device_ids)) == 2000

        before_release = next(r for r in Store(data_dir / "ota.db").list_releases() if r.version == "1.1.0")
        before_members = {device_id for device_id in device_ids if in_rollout(device_id, before_release)}
        assert before_release.rollout == 25
        assert 400 <= len(before_members) <= 600  # approximately 25% of 2,000 IDs

        server.stop()
        server.start()

        after_release = next(r for r in Store(data_dir / "ota.db").list_releases() if r.version == "1.1.0")
        after_members = {device_id for device_id in device_ids if in_rollout(device_id, after_release)}
        assert after_release.rollout == 25
        assert after_members == before_members
        assert len(after_members) == len(before_members)
    finally:
        server.stop()
