"""Run the happy path and every failure scenario against a real server process.

    python scripts/demo.py

Everything happens in a temporary folder (server data, credentials, keys, devices), so ./var,
./keys and ./device are never touched. Prints each step and a PASS/FAIL summary; exits 1 if
any scenario fails.
"""

from __future__ import annotations

import contextlib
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
TARGET = ["--tenant", "acme", "--model", "thermo-v1"]  # device-001's tenant and hardware model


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
        self.files = work / "files"
        self.files.mkdir()
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server: subprocess.Popen | None = None
        self._server_stack = contextlib.ExitStack()
        self.checks: list[Check] = []

    # processes ----------------------------------------------------------------------

    def _run(self, args: list[str], fault: str | None = None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "OTA_FAULT"}
        if fault:
            env["OTA_FAULT"] = fault
        return subprocess.run(
            args, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
        )

    def admin(self, *args: str, show: bool = True) -> str:
        proc = self._run([PY, "-m", "ota.admin", "--server", self.url, "--data-dir", str(self.data), *args])
        if show:
            print(f"  $ ota.admin {' '.join(args)}")
            for line in (proc.stdout + proc.stderr).strip().splitlines():
                print(f"    {line}")
        if proc.returncode != 0:
            raise SystemExit(f"admin command failed: {args}")
        return proc.stdout

    def publish(self, version: str, path: Path, *extra: str) -> None:
        key = [] if "--key" in extra else ["--key", str(self.keys / "signing.key")]
        self.admin("publish", version, str(path), *TARGET, *extra, *key)

    def provision(self, device_id: str) -> Path:
        device_dir = self.work / device_id
        self.admin("provision", device_id, str(device_dir), "--public-key", str(self.keys / "signing.pub"))
        return device_dir

    def client(self, device_dir: Path, fault: str | None = None, *extra: str) -> subprocess.CompletedProcess:
        args = [PY, "-m", "ota.client", "update", "--server", self.url, "--device-dir", str(device_dir)]
        args += ["--backoff", "0.1", *extra]
        print(f"  $ ota.client update --device-dir {device_dir.name}{f'   (OTA_FAULT={fault})' if fault else ''}")
        proc = self._run(args, fault)
        for line in proc.stderr.strip().splitlines():
            print(f"    {line}")
        return proc

    def start_server(self) -> None:
        log_path = self.work / "server.log"
        server_log = self._server_stack.enter_context(log_path.open("a", encoding="utf-8"))
        self.server = subprocess.Popen(
            [PY, "-m", "ota.server", "--port", str(self.port), "--data-dir", str(self.data)],
            cwd=ROOT,
            stdout=server_log,
            stderr=subprocess.STDOUT,
        )
        with requests.Session() as session:
            session.trust_env = False
            for _ in range(150):
                if (code := self.server.poll()) is not None:
                    self.stop_server()
                    raise SystemExit(f"server exited early with code {code}; see server.log")
                try:
                    if session.get(f"{self.url}/healthz", timeout=2).ok:
                        print(f"  server running at {self.url} (data: {self.data.name}/)")
                        return
                except requests.RequestException:
                    time.sleep(0.1)
        self.stop_server()
        raise SystemExit("server did not start; see server.log")

    def stop_server(self) -> None:
        was_running = self.server is not None
        try:
            if self.server and self.server.poll() is None:
                self.server.terminate()
                try:
                    self.server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.server.kill()
                    self.server.wait(timeout=5)
        finally:
            self.server = None
            self._server_stack.close()
        if was_running:
            print("  server stopped")

    # helpers ------------------------------------------------------------------------

    def make_file(self, version: str, *, inside: str | None = None, extra: bytes = b"") -> Path:
        """A healthy app file for `version`; `inside` writes a different version into it."""
        sample = ROOT / "samples" / f"app-{version}.txt"
        if sample.exists() and inside is None:
            body = sample.read_bytes()
        else:
            body = f"app_name = demo-thermostat\napp_version = {inside or version}\n".encode()
        path = self.files / f"app-{version}.txt"
        path.write_bytes(body + extra)
        return path

    @staticmethod
    def state_version(device_dir: Path) -> str:
        path = device_dir / "state.json"
        return json.loads(path.read_text())["version"] if path.exists() else "0.0.0"

    @staticmethod
    def file_version(device_dir: Path) -> str | None:
        app = device_dir / "app.data"
        if not app.exists():
            return None
        for line in app.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("app_version"):
                return line.split("=", 1)[1].strip()
        return None

    def expect(self, title, device_dir, proc, exit_code, version, contains="", extra_ok=True, note="") -> None:
        state, on_disk = self.state_version(device_dir), self.file_version(device_dir)
        problems = []
        if proc.returncode != exit_code:
            problems.append(f"exit {proc.returncode}, expected {exit_code}")
        if state != version:
            problems.append(f"state says {state}, expected {version}")
        expected_file = None if version == "0.0.0" else version
        if exit_code != 99 and on_disk != expected_file:
            problems.append(f"app.data is {on_disk}, expected {expected_file}")
        if contains and contains not in proc.stderr:
            problems.append(f"output lacks {contains!r}")
        if not extra_ok:
            problems.append(note or "extra check failed")
        detail = f"exit {proc.returncode}, {device_dir.name} on {state}"
        if problems:
            detail += "; " + "; ".join(problems)
        elif note:
            detail += f"; {note}"
        self.checks.append(Check(title, not problems, detail))
        print(f"  => {'PASS' if not problems else 'FAIL'}: {detail}\n")

    def outbox(self, device_dir: Path) -> list:
        return json.loads((device_dir / "state.json").read_text())["outbox"]

    def admin_get(self, path: str) -> object:
        token = (self.data / "credentials" / "admin.token").read_text().strip()
        return requests.get(self.url + path, headers={"Authorization": f"Bearer {token}"}, timeout=5).json()

    # the story ----------------------------------------------------------------------

    def run(self) -> bool:
        step = 0

        def heading(text: str) -> None:
            nonlocal step
            step += 1
            print(f"== {step}. {text}")

        heading("Set up: signing keys, server (seeds 3 devices + admin token), provision device-001")
        self.admin("keygen", "--out-dir", str(self.keys))
        self.start_server()
        print(f"    credentials written: {', '.join(sorted(p.name for p in (self.data / 'credentials').iterdir()))}")
        d1 = self.provision("device-001")
        print()

        heading("Fresh device installs the first release")
        self.publish("1.0.0", self.make_file("1.0.0"), "--notes", "first release")
        self.expect("fresh install", d1, self.client(d1), 0, "1.0.0")

        heading("Normal update")
        self.publish("1.1.0", self.make_file("1.1.0"))
        self.expect("update 1.0.0 -> 1.1.0", d1, self.client(d1), 0, "1.1.0")

        heading("Nothing new: server answers 204, already up to date")
        self.expect("up to date (204)", d1, self.client(d1), 0, "1.1.0", "already up to date")

        heading("Other tenant / other hardware model: not offered acme/thermo-v1 releases")
        d2, d3 = self.provision("device-002"), self.provision("device-003")
        self.expect("acme/thermo-v2 not offered", d2, self.client(d2), 0, "0.0.0", "already up to date")
        self.expect("globex/thermo-v1 not offered", d3, self.client(d3), 0, "0.0.0", "already up to date")

        heading("Wrong credentials: another device's token is refused (403)")
        identity = json.loads((d1 / "identity.json").read_text())
        stolen = {**identity, "token": json.loads((d2 / "identity.json").read_text())["token"]}
        (d1 / "identity.json").write_text(json.dumps(stolen))
        self.expect("other device's token refused", d1, self.client(d1), 3, "1.1.0", "HTTP 403")
        (d1 / "identity.json").write_text(json.dumps(identity))

        heading("Staged rollout at 0% holds a release back")
        self.publish("1.2.0", self.make_file("1.2.0"), "--rollout", "0")
        self.expect("rollout 0% not offered", d1, self.client(d1), 0, "1.1.0", "already up to date")
        self.admin("rollout", "1.2.0", "100", *TARGET)

        heading("Activation fails right after the swap -> automatic rollback")
        self.expect("rollback on activation failure", d1, self.client(d1, "after-swap"), 1, "1.1.0", "rolled back")

        heading("Power loss right after the swap (process killed)")
        crashed = self.client(d1, "crash-after-swap")
        print(f"    (process exited with code {crashed.returncode}; app.data now holds {self.file_version(d1)})")
        self.expect("crash mid-activation", d1, crashed, 99, "1.1.0")

        heading("Next start recovers (rollback), then installs cleanly")
        self.expect("recovery after crash", d1, self.client(d1), 0, "1.2.0", "was interrupted")

        heading("Broken build: health check rejects the candidate BEFORE activation")
        self.publish("1.3.0", ROOT / "samples" / "app-1.3.0-broken.txt", "--notes", "built from 1.2.0 sources")
        proc = self.client(d1)
        self.expect(
            "broken build never activated", d1, proc, 1, "1.2.0", "stage 'health'", "activating" not in proc.stderr
        )
        self.admin("revoke", "1.3.0", *TARGET)

        heading("Artifact corrupted on the server -> hash mismatch")
        source = self.make_file("1.4.0")
        self.publish("1.4.0", source)
        artifact = self.data / "artifacts" / hashlib.sha256(source.read_bytes()).hexdigest()
        artifact.write_bytes(artifact.read_bytes().replace(b"1.4.0", b"6.6.6"))
        print("    (overwrote the stored artifact with same-size, different bytes)")
        self.expect("corrupted artifact rejected", d1, self.client(d1), 1, "1.2.0", "sha256 mismatch")

        heading("Release signed with someone else's key -> refused")
        self.admin("keygen", "--out-dir", str(self.work / "attacker"))
        self.publish("1.5.0", self.make_file("1.5.0"), "--key", str(self.work / "attacker" / "signing.key"))
        self.expect("forged signature rejected", d1, self.client(d1), 1, "1.2.0", "signature is invalid")

        heading("Bad releases revoked -> no longer offered")
        self.admin("revoke", "1.4.0", *TARGET)
        self.admin("revoke", "1.5.0", *TARGET)
        self.expect("revoked not offered", d1, self.client(d1), 0, "1.2.0", "already up to date")

        heading("Connection drops mid-download -> resumed, not restarted")
        big = self.make_file("1.6.0", extra=b"# padding\n" * 50_000)  # ~500 KB
        self.publish("1.6.0", big)
        proc = self.client(d1, "download-interrupt")
        self.expect("download resumed", d1, proc, 0, "1.6.0", "resuming download at byte")

        heading("Status report cannot be sent -> queued in state.json, delivered next run")
        self.publish("1.7.0", self.make_file("1.7.0"))
        proc = self.client(d1, "report-send")
        queued = len(self.outbox(d1))
        self.expect("report queued", d1, proc, 0, "1.7.0", "kept for the next run", queued == 1, f"{queued} queued")
        proc = self.client(d1)
        left = len(self.outbox(d1))
        self.expect("queued report delivered", d1, proc, 0, "1.7.0", "delivered 1 status report", left == 0, "0 queued")

        heading("Server down -> device unchanged")
        before = {d["device_id"]: d for d in self.admin_get("/devices")}
        self.stop_server()
        self.expect("server unreachable", d1, self.client(d1), 2, "1.7.0", "cannot reach update server")

        heading("Server restarted on the same data -> nothing lost")
        self.start_server()
        after = {d["device_id"]: d for d in self.admin_get("/devices")}
        same = after == before and after["device-001"]["current_version"] == "1.7.0"
        note = f"server still records device-001 on {after['device-001']['current_version']}"
        self.expect("state survives restart", d1, self.client(d1), 0, "1.7.0", "already up to date", same, note)

        heading("Server view: devices and every report they sent")
        self.admin("devices")
        self.admin("reports")
        print()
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
