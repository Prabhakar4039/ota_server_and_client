"""The admin CLI against a real server: keygen, publish (store + POST /releases), rollout,
revoke, listings and device provisioning."""

import hashlib
import json

import pytest

from ota import admin
from tests.conftest import MODEL, TENANT, content_for, unused_port


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "app.bin"
    path.write_bytes(content_for("1.1.0"))
    return path


def test_keygen_creates_both_keys_and_refuses_to_overwrite(tmp_path, capsys):
    out = tmp_path / "newkeys"
    assert admin.main(["keygen", "--out-dir", str(out)]) == 0
    assert (out / "signing.key").is_file() and (out / "signing.pub").is_file()
    original = (out / "signing.key").read_bytes()

    assert admin.main(["keygen", "--out-dir", str(out)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert (out / "signing.key").read_bytes() == original

    assert admin.main(["keygen", "--out-dir", str(out), "--force"]) == 0
    assert (out / "signing.key").read_bytes() != original


def test_publish_stores_the_artifact_then_registers_it_over_http(publish, store, data_dir):
    artifact = publish("1.1.0")
    assert artifact.read_bytes() == content_for("1.1.0")
    assert artifact.name == hashlib.sha256(content_for("1.1.0")).hexdigest()  # content-addressed
    release = store.find_release(TENANT, MODEL, "1.1.0")
    assert release is not None and release.sha256 == artifact.name


def test_published_versions_are_immutable(publish, admin_cli, keys, source, capsys):
    publish("1.1.0")
    code = admin_cli("publish", "1.1.0", str(source), "--tenant", TENANT, "--model", MODEL, "--key", str(keys.private))
    assert code == 1
    assert "HTTP 409" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["1.1", "{source}"], "invalid version"),
        (["1.1.0", "{source}", "--tenant", "ACME"], "invalid tenant"),
        (["1.1.0", "{source}", "--model", "thermo v1"], "invalid hardware model"),
        (["1.1.0", "{source}", "--rollout", "101"], "between 0 and 100"),
        (["1.1.0", "missing.bin"], "file not found"),
        (["1.1.0", "{empty}"], "is empty"),
        (["1.1.0", "{source}", "--key", "no/such.key"], "run 'python -m ota.admin keygen'"),
    ],
)
def test_publish_rejects_bad_input(tmp_path, admin_cli, keys, source, capsys, args, message):
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    args = [a.format(source=source, empty=empty) for a in args]
    for flag, default in (("--tenant", TENANT), ("--model", MODEL), ("--key", str(keys.private))):
        if flag not in args:
            args += [flag, default]
    assert admin_cli("publish", *args) == 1
    assert message in capsys.readouterr().err


def test_publish_needs_a_running_server(app, data_dir, keys, source, capsys):
    dead = f"http://127.0.0.1:{unused_port()}"
    code = admin.main(
        ["--server", dead, "--data-dir", str(data_dir), "publish", "1.1.0", str(source),
         "--tenant", TENANT, "--model", MODEL, "--key", str(keys.private)]
    )  # fmt: skip
    assert code == 1
    assert "cannot reach the server" in capsys.readouterr().err


def test_wrong_admin_token_is_refused(server_url, data_dir, capsys):
    code = admin.main(["--server", server_url, "--data-dir", str(data_dir), "--admin-token", "wrong", "releases"])
    assert code == 1
    assert "HTTP 401" in capsys.readouterr().err


def test_missing_admin_token_is_explained(server_url, tmp_path, capsys):
    code = admin.main(["--server", server_url, "--data-dir", str(tmp_path / "elsewhere"), "releases"])
    assert code == 1
    assert "no admin token" in capsys.readouterr().err


def test_rollout_and_revoke(publish, admin_cli, store):
    publish("1.1.0")
    target = ["--tenant", TENANT, "--model", MODEL]
    assert admin_cli("rollout", "1.1.0", "25", *target) == 0
    assert store.find_release(TENANT, MODEL, "1.1.0").rollout == 25
    assert admin_cli("rollout", "1.1.0", "-1", *target) == 1
    assert admin_cli("rollout", "9.9.9", "50", *target) == 1
    assert admin_cli("rollout", "1.1.0", "50", "--tenant", "globex", "--model", MODEL) == 1  # wrong target

    assert admin_cli("revoke", "1.1.0", *target) == 0
    assert store.find_release(TENANT, MODEL, "1.1.0").revoked
    assert admin_cli("revoke", "9.9.9", *target) == 1


def test_provision_loads_identity_and_public_key(tmp_path, data_dir, keys, creds):
    device_dir = tmp_path / "dev"
    code = admin.main(
        ["--data-dir", str(data_dir), "provision", "device-002", str(device_dir), "--public-key", str(keys.public)]
    )
    assert code == 0
    assert json.loads((device_dir / "identity.json").read_text()) == creds.device("device-002")
    assert (device_dir / "signing.pub").read_bytes() == keys.public.read_bytes()


@pytest.mark.parametrize("device_id", ["device-999", "bad id"])
def test_provision_unknown_device_fails(tmp_path, data_dir, keys, app, device_id, capsys):
    code = admin.main(
        ["--data-dir", str(data_dir), "provision", device_id, str(tmp_path / "dev"), "--public-key", str(keys.public)]
    )
    assert code == 1


def test_listing_commands_print_tables(publish, admin_cli, device, capsys):
    assert admin_cli("reports") == 0
    assert "(none)" in capsys.readouterr().out

    publish("1.1.0")
    assert device.update() == 0
    capsys.readouterr()
    for command in ("releases", "devices", "reports"):
        assert admin_cli(command) == 0
    out = capsys.readouterr().out
    assert "1.1.0" in out and "device-001" in out and "success" in out and "globex" in out
