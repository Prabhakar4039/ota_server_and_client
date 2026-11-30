"""Shared fixtures: signing keys, a real server on a random port, a publish helper and a device."""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from ota import admin
from ota.client import cli, faults
from ota.server.app import create_app
from ota.server.store import Store
from ota.signing import generate_keypair

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Keys:
    private: Path
    public: Path


@dataclass
class Device:
    dir: Path
    server_url: str
    public_key: Path
    device_id: str = "device-001"

    def args(self, *extra: str, server: str | None = None) -> list[str]:
        return [
            "update",
            "--server", server or self.server_url,
            "--device-dir", str(self.dir),
            "--public-key", str(self.public_key),
            "--device-id", self.device_id,
            "--backoff", "0",
            *extra,
        ]  # fmt: skip

    def update(self, *extra: str, server: str | None = None) -> int:
        return cli.main(self.args(*extra, server=server))

    @property
    def state(self) -> dict:
        return json.loads((self.dir / "state.json").read_text(encoding="utf-8"))

    @property
    def app_data(self) -> bytes | None:
        path = self.dir / "app.data"
        return path.read_bytes() if path.exists() else None

    def staging_files(self) -> list[str]:
        staging = self.dir / "staging"
        return sorted(p.name for p in staging.iterdir()) if staging.exists() else []


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def content_for(version: str) -> bytes:
    return f"app_name = demo-thermostat\napp_version = {version}\n".encode()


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
def store(data_dir: Path) -> Store:
    return Store(data_dir / "ota.db")


@pytest.fixture
def publish(tmp_path: Path, data_dir: Path, keys: Keys) -> Callable[..., Path]:
    """publish("1.1.0") signs and stores a release through the real admin CLI.
    Returns the path of the stored artifact, so tests can tamper with it."""
    sources = tmp_path / "sources"
    sources.mkdir()

    def _publish(
        version: str,
        content: bytes | None = None,
        *,
        channel: str = "stable",
        rollout: int = 100,
        key: Path | None = None,
    ) -> Path:
        body = content if content is not None else content_for(version)
        source = sources / f"app-{version}.bin"
        source.write_bytes(body)
        code = admin.main(
            [
                "--data-dir", str(data_dir),
                "publish", version, str(source),
                "--channel", channel,
                "--rollout", str(rollout),
                "--key", str(key or keys.private),
            ]
        )  # fmt: skip
        assert code == 0, "publish failed"
        return data_dir / "blobs" / hashlib.sha256(body).hexdigest()

    return _publish


@pytest.fixture
def server_url(data_dir: Path) -> Iterator[str]:
    """The real Flask app served over real HTTP on a free port, in a background thread."""
    httpd = make_server("127.0.0.1", 0, create_app(data_dir), threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    thread.join(timeout=5)


@pytest.fixture
def device(tmp_path: Path, server_url: str, keys: Keys) -> Device:
    return Device(tmp_path / "device", server_url, keys.public)
