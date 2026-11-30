import hashlib

import pytest

from ota import admin


def run(data_dir, *args):
    return admin.main(["--data-dir", str(data_dir), *args])


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "app.bin"
    path.write_bytes(b"app_version = 1.1.0\n")
    return path


def test_keygen_creates_both_keys_and_refuses_to_overwrite(tmp_path, data_dir, capsys):
    out = tmp_path / "newkeys"
    assert run(data_dir, "keygen", "--out-dir", str(out)) == 0
    assert (out / "signing.key").is_file() and (out / "signing.pub").is_file()
    original = (out / "signing.key").read_bytes()

    assert run(data_dir, "keygen", "--out-dir", str(out)) == 1
    assert "already exists" in capsys.readouterr().err
    assert (out / "signing.key").read_bytes() == original

    assert run(data_dir, "keygen", "--out-dir", str(out), "--force") == 0
    assert (out / "signing.key").read_bytes() != original


def test_publish_stores_the_file_under_its_own_hash(data_dir, keys, source, store):
    assert run(data_dir, "publish", "1.1.0", str(source), "--key", str(keys.private)) == 0
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert (data_dir / "blobs" / digest).read_bytes() == source.read_bytes()
    assert store.get_release("1.1.0").sha256 == digest


def test_published_versions_are_immutable(data_dir, keys, source, capsys):
    assert run(data_dir, "publish", "1.1.0", str(source), "--key", str(keys.private)) == 0
    assert run(data_dir, "publish", "1.1.0", str(source), "--key", str(keys.private)) == 1
    assert "already published" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["1.1", "{source}"], "invalid version"),
        (["1.1.0", "{source}", "--channel", "BETA"], "invalid channel"),
        (["1.1.0", "{source}", "--rollout", "101"], "between 0 and 100"),
        (["1.1.0", "missing.bin"], "file not found"),
        (["1.1.0", "{empty}"], "is empty"),
        (["1.1.0", "{source}", "--key", "no/such.key"], "run 'python -m ota.admin keygen'"),
    ],
)
def test_publish_rejects_bad_input(tmp_path, data_dir, keys, source, capsys, args, message):
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    args = [a.format(source=source, empty=empty) for a in args]
    if "--key" not in args:
        args += ["--key", str(keys.private)]
    assert run(data_dir, "publish", *args) == 1
    assert message in capsys.readouterr().err


def test_rollout_and_revoke(publish, data_dir, store, capsys):
    publish("1.1.0")
    assert run(data_dir, "rollout", "1.1.0", "25") == 0
    assert store.get_release("1.1.0").rollout == 25
    assert run(data_dir, "rollout", "1.1.0", "-1") == 1
    assert run(data_dir, "rollout", "9.9.9", "50") == 1

    assert run(data_dir, "revoke", "1.1.0") == 0
    assert store.get_release("1.1.0").revoked
    assert run(data_dir, "revoke", "9.9.9") == 1


def test_listing_commands_print_tables(publish, data_dir, store, capsys):
    assert run(data_dir, "reports") == 0
    assert "(none)" in capsys.readouterr().out

    publish("1.1.0")
    store.touch_device("device-001", "stable", "1.0.0")
    store.add_report(device_id="device-001", from_version="1.0.0", to_version="1.1.0", status="success")

    for command in ("releases", "devices", "reports"):
        assert run(data_dir, command) == 0
    out = capsys.readouterr().out
    assert "1.1.0" in out and "device-001" in out and "success" in out
