"""Run the happy path and every failure scenario against a real server process.

    python scripts/demo.py

Everything happens in a temporary folder (server data, keys, device), so ./var, ./keys and
./device are never touched. Prints each step and a PASS/FAIL summary; exits 1 if any fail.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


@dataclass
class Check:
    title: str
    passed: bool
    detail: str


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Demo:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.data = work / "var"
        self.keys = work / "keys"
        self.device = work / "device"
        self.files = work / "files"
        self.files.mkdir()
        self.url = f"http://127.0.0.1:{free_port()}"
        self.server: subprocess.Popen | None = None
        self.checks: list[Check] = []

    # processes ----------------------------------------------------------------

    def _run(self, args: list[str], fault: str | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "OTA_FAULT"}
        if fault:
            env["OTA_FAULT"] = fault
        return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)

    def admin(self, *args: str) -> None:
        proc = self._run([PY, "-m", "ota.admin", "--data-dir", str(self.data), *args])
        print(f"  $ ota.admin {' '.join(args)}")
        for line in (proc.stdout + proc.stderr).strip().splitlines():
            print(f"    {line}")
        if proc.returncode != 0:
            raise SystemExit(f"admin command failed: {args}")

    def publish(self, version: str, path: Path, *extra: str) -> None:
        key = [] if "--key" in extra else ["--key", str(self.keys / "signing.key")]
        self.admin("publish", version, str(path), *extra, *key)

    def client(self, fault: str | None = None) -> subprocess.CompletedProcess:
        args = [
            PY, "-m", "ota.client", "update",
            "--server", self.url,
            "--device-dir", str(self.device),
            "--public-key", str(self.keys / "signing.pub"),
            "--backoff", "0.1",
        ]  # fmt: skip
        print(f"  $ ota.client update{f'   (OTA_FAULT={fault})' if fault else ''}")
        proc = self._run(args, fault)
        for line in proc.stderr.strip().splitlines():
            print(f"    {line}")
        return proc

    def start_server(self) -> None:
        log = open(self.work / "server.log", "w")  # noqa: SIM115 - closed in stop_server
        self.server = subprocess.Popen(
            [PY, "-m", "ota.server", "--port", self.url.rsplit(":", 1)[1], "--data-dir", str(self.data)],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self._server_log = log
        for _ in range(100):
            try:
                if requests.get(f"{self.url}/healthz", timeout=1).ok:
                    print(f"  server running at {self.url}")
                    return
            except requests.ConnectionError:
                time.sleep(0.1)
        raise SystemExit("server did not start; see server.log")

    def stop_server(self) -> None:
        if self.server:
            self.server.terminate()
            self.server.wait(timeout=10)
            self.server = None
            self._server_log.close()
            print("  server stopped")

    # helpers ------------------------------------------------------------------

    def make_file(self, version: str, extra: bytes = b"") -> Path:
        path = self.files / f"app-{version}.txt"
        sample = ROOT / "samples" / f"app-{version}.txt"
        body = sample.read_bytes() if sample.exists() else f"app_version = {version}\n".encode()
        path.write_bytes(body + extra)
        return path

    def state_version(self) -> str:
        return json.loads((self.device / "state.json").read_text())["version"]

    def file_version(self) -> str | None:
        app = self.device / "app.data"
        if not app.exists():
            return None
        for line in app.read_text().splitlines():
            if line.startswith("app_version"):
                return line.split("=", 1)[1].strip()
        return None

    def expect(self, title: str, proc, exit_code: int, version: str, contains: str = "") -> None:
        state, on_disk = self.state_version(), self.file_version()
        problems = []
        if proc.returncode != exit_code:
            problems.append(f"exit {proc.returncode}, expected {exit_code}")
        if state != version:
            problems.append(f"state says {state}, expected {version}")
        if exit_code != 99 and on_disk != version:
            problems.append(f"app.data is {on_disk}, expected {version}")
        if contains and contains not in proc.stderr:
            problems.append(f"output lacks {contains!r}")
        detail = f"exit {proc.returncode}, device on {state}" + (
            f"; {'; '.join(problems)}" if problems else ""
        )
        self.checks.append(Check(title, not problems, detail))
        print(f"  => {'PASS' if not problems else 'FAIL'}: {detail}\n")

    # the story ----------------------------------------------------------------

    def run(self) -> bool:
        step = 0

        def heading(text: str) -> None:
            nonlocal step
            step += 1
            print(f"== {step}. {text}")

        heading("Set up: signing keys and a running server")
        self.admin("keygen", "--out-dir", str(self.keys))
        self.start_server()
        print()

        heading("Fresh device installs the first release")
        self.publish("1.0.0", self.make_file("1.0.0"), "--notes", "first release")
        self.expect("fresh install", self.client(), 0, "1.0.0")

        heading("Normal update")
        self.publish("1.1.0", self.make_file("1.1.0"))
        self.expect("update 1.0.0 -> 1.1.0", self.client(), 0, "1.1.0")

        heading("Nothing new: already up to date")
        self.expect("up to date", self.client(), 0, "1.1.0", "already up to date")

        heading("Staged rollout at 0% holds a release back")
        self.publish("1.2.0", self.make_file("1.2.0"), "--rollout", "0")
        self.expect("rollout 0% not offered", self.client(), 0, "1.1.0", "already up to date")
        self.admin("rollout", "1.2.0", "100")

        heading("Install fails right after the swap -> automatic rollback")
        self.expect("rollback on install failure", self.client("after-swap"), 1, "1.1.0", "rolled back")

        heading("Power loss right after the swap (process killed)")
        crashed = self.client("crash-after-swap")
        print(
            f"    (process exited with code {crashed.returncode}; app.data now holds {self.file_version()})"
        )
        self.expect("crash mid-install", crashed, 99, "1.1.0")

        heading("Next start recovers (rollback), then installs cleanly")
        self.expect("recovery after crash", self.client(), 0, "1.2.0", "was interrupted")

        heading("Artifact corrupted on the server -> hash mismatch")
        source = self.make_file("1.3.0")
        self.publish("1.3.0", source)
        blob = self.data / "blobs" / hashlib.sha256(source.read_bytes()).hexdigest()
        blob.write_bytes(blob.read_bytes().replace(b"1.3.0", b"6.6.6"))
        print("    (overwrote the stored artifact with same-size, different bytes)")
        self.expect("corrupted artifact rejected", self.client(), 1, "1.2.0", "sha256 mismatch")

        heading("Release signed with someone else's key -> refused")
        self.admin("keygen", "--out-dir", str(self.work / "attacker"))
        self.publish("1.4.0", self.make_file("1.4.0"), "--key", str(self.work / "attacker" / "signing.key"))
        self.expect("forged signature rejected", self.client(), 1, "1.2.0", "signature is invalid")

        heading("Bad releases revoked -> no longer offered")
        self.admin("revoke", "1.3.0")
        self.admin("revoke", "1.4.0")
        self.expect("revoked not offered", self.client(), 0, "1.2.0", "already up to date")

        heading("Connection drops mid-download -> resumed, not restarted")
        big = self.make_file("1.5.0", extra=b"# padding\n" * 50_000)  # ~500 KB
        self.publish("1.5.0", big)
        self.expect(
            "download resumed", self.client("download-interrupt"), 0, "1.5.0", "resuming download at byte"
        )

        heading("Server reports: every result the devices sent")
        self.admin("reports")
        print()

        heading("Server down -> device unchanged")
        self.stop_server()
        self.expect("server unreachable", self.client(), 2, "1.5.0", "cannot reach update server")

        return all(check.passed for check in self.checks)

    def summary(self) -> None:
        print("== Summary")
        width = max(len(c.title) for c in self.checks)
        for check in self.checks:
            print(f"  {'PASS' if check.passed else 'FAIL'}  {check.title.ljust(width)}  {check.detail}")
        passed = sum(c.passed for c in self.checks)
        print(f"\n  {passed}/{len(self.checks)} scenarios passed")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ota-demo-") as tmp:
        demo = Demo(Path(tmp))
        try:
            ok = demo.run()
        finally:
            demo.stop_server()
        demo.summary()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
