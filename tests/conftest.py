"""Shared fixtures: signing keys, a seeded server (in-process and over real HTTP), admin and
device helpers. Every test gets its own temporary folder, so tests never share state."""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from flask import Flask
from werkzeug.serving import make_server

from ota import admin
from ota.client import cli, faults
from ota.server.app import create_app
from ota.server.store import Store
from ota.signing import generate_keypair, load_private_key, sign_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
TENANT, MODEL = "acme", "thermo-v1"  # device-001's tenant and hardware model


def content_for(version: str) -> bytes:
    """A healthy app file for this version."""
    return f"app_name = demo-thermostat\napp_version = {version}\n".encode()


def big_content_for(version: str) -> bytes:
    """A healthy app file of about 400 KB, so a download spans several 64 KB chunks."""
    return content_for(version) + b"# padding to make the file bigger than one download chunk\n" * 7000


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@dataclass
class Keys:
    private: Path
    public: Path


class Credentials:
    """Reads the credential files the server writes when it seeds a new database."""

    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir / "credentials"

    @property
    def admin_token(self) -> str:
        return (self.dir / "admin.token").read_text(encoding="utf-8").strip()

    def device(self, device_id: str) -> dict:
        return json.loads((self.dir / f"{device_id}.json").read_text(encoding="utf-8"))

    def device_token(self, device_id: str) -> str:
        return self.device(device_id)["token"]


@dataclass
class Device:
    device_id: str
    dir: Path
    server_url: str

    def args(self, *extra: str, server: str | None = None) -> list[str]:
        return [
            "update",
            "--server", server or self.server_url,
            "--device-dir", str(self.dir),
            "--backoff", "0",
            *extra,
        ]  # fmt: skip

    def update(self, *extra: str, server: str | None = None) -> int:
        return cli.main(self.args(*extra, server=server))

    @property
    def state(self) -> dict:
        """state.json, or the client's defaults when it has never had a reason to write one
        (a fresh device that was told 'nothing new' or was refused; see DEBUG_LOG entry 4)."""
        path = self.dir / "state.json"
        if not path.exists():
            return {"version": "0.0.0", "previous_version": None, "pending": None, "last_result": None, "outbox": []}
        return json.loads(path.read_text(encoding="utf-8"))

    @property
    def app_data(self) -> bytes | None:
        path = self.dir / "app.data"
        return path.read_bytes() if path.exists() else None

    def staging_files(self) -> list[str]:
        staging = self.dir / "staging"
        return sorted(p.name for p in staging.iterdir()) if staging.exists() else []

    def set_identity(self, **changes: str) -> None:
        path = self.dir / "identity.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}), encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_faults(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(faults.ENV_VAR, raising=False)
    faults.reset()
    yield
    faults.reset()


@pytest.fixture
def keys(tmp_path: Path) -> Keys:
    pair = Keys(tmp_path / "keys" / "signing.key", tmp_path / "keys" / "signing.pub")
    generate_keypair(pair.private, pair.public)
    return pair


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "var"


@pytest.fixture
def app(data_dir: Path) -> Flask:
    """A fresh server application. Creating it seeds the three devices and the admin token."""
    return create_app(data_dir)


@pytest.fixture
def store(app: Flask) -> Store:
    return app.config["OTA_STORE"]


@pytest.fixture
def creds(app: Flask, data_dir: Path) -> Credentials:
    return Credentials(data_dir)


@pytest.fixture
def server_url(app: Flask) -> Iterator[str]:
    """The real Flask app served over real HTTP on a free port, in a background thread."""
    httpd = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    thread.join(timeout=5)


@pytest.fixture
def admin_cli(data_dir: Path, server_url: str) -> Callable[..., int]:
    def run(*args: str) -> int:
        return admin.main(["--server", server_url, "--data-dir", str(data_dir), *args])

    return run


@pytest.fixture
def publish(tmp_path: Path, data_dir: Path, keys: Keys, admin_cli) -> Callable[..., Path]:
    """publish("1.1.0") stores, signs and registers a release through the real admin CLI and
    the real HTTP API. Returns the path of the stored artifact, so tests can tamper with it."""
    sources = tmp_path / "sources"
    sources.mkdir()

    def _publish(
        version: str,
        content: bytes | None = None,
        *,
        tenant: str = TENANT,
        model: str = MODEL,
        rollout: int = 100,
        key: Path | None = None,
    ) -> Path:
        body = content if content is not None else content_for(version)
        source = sources / f"{tenant}-{model}-{version}.bin"
        source.write_bytes(body)
        code = admin_cli(
            "publish", version, str(source),
            "--tenant", tenant, "--model", model,
            "--rollout", str(rollout),
            "--key", str(key or keys.private),
        )  # fmt: skip
        assert code == 0, "publish failed"
        return data_dir / "artifacts" / hashlib.sha256(body).hexdigest()

    return _publish


@pytest.fixture
def register(data_dir: Path, keys: Keys, creds: Credentials) -> Callable:
    """register(client, "1.1.0") does what `ota.admin publish` does, through a Flask test
    client: store the artifact, sign the manifest, POST /releases. Returns the response."""

    def _register(
        client,
        version: str,
        content: bytes | None = None,
        *,
        tenant: str = TENANT,
        model: str = MODEL,
        rollout: int = 100,
        overrides: dict | None = None,
        store_file: bool = True,
    ):
        body_bytes = content if content is not None else content_for(version)
        sha256 = hashlib.sha256(body_bytes).hexdigest()
        if store_file:
            artifacts = data_dir / "artifacts"
            artifacts.mkdir(parents=True, exist_ok=True)
            (artifacts / sha256).write_bytes(body_bytes)
        manifest = {
            "hardware_model": model,
            "sha256": sha256,
            "size": len(body_bytes),
            "tenant": tenant,
            "version": version,
        }
        body = {
            **manifest,
            "rollout": rollout,
            "signature": sign_manifest(manifest, load_private_key(keys.private)),
            **(overrides or {}),
        }
        return client.post("/releases", json=body, headers=bearer(creds.admin_token))

    return _register


@pytest.fixture
def make_device(tmp_path: Path, data_dir: Path, keys: Keys, server_url: str) -> Callable[..., Device]:
    """make_device("device-002") provisions a seeded device into its own folder."""

    def _make(device_id: str = "device-001") -> Device:
        directory = tmp_path / device_id
        code = admin.main(
            ["--data-dir", str(data_dir), "provision", device_id, str(directory), "--public-key", str(keys.public)]
        )
        assert code == 0, "provision failed"
        return Device(device_id, directory, server_url)

    return _make


@pytest.fixture
def device(make_device) -> Device:
    return make_device("device-001")
