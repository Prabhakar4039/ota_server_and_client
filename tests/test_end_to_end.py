"""Whole-system tests: real server over HTTP, real device folder, real admin CLI.

Each failure test checks the same promise: the device keeps running a complete, verified
version, the state file agrees with what is on disk, and the server hears what happened.
"""

import os
import subprocess
import sys

import pytest

from ota import admin
from ota.client import cli, faults
from ota.client.cli import EXIT_FAILED, EXIT_LOCAL_ERROR, EXIT_OK, EXIT_UNREACHABLE
from ota.signing import generate_keypair
from tests.conftest import REPO_ROOT, content_for, unused_port

BIG = bytes(range(256)) * 1200  # ~300 KB, several 64 KB chunks, so a resume is visible


def assert_runs(device, version):
    assert device.state["version"] == version
    assert device.state["pending"] is None
    assert device.app_data == content_for(version)
    assert not (device.dir / "app.data.prev").exists()


def latest_report(store):
    return store.list_reports(limit=1)[0]


# happy path ---------------------------------------------------------------------


def test_fresh_device_installs_the_newest_release(publish, device, store):
    publish("1.0.0")
    publish("1.1.0")

    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")
    assert device.state["previous_version"] == "0.0.0"
    assert device.staging_files() == []
    assert latest_report(store)["status"] == "success"


def test_update_then_up_to_date(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")
    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")
    assert device.state["previous_version"] == "1.0.0"

    assert device.update() == EXIT_OK
    assert device.state["last_result"]["outcome"] == "updated"  # no-op run leaves it alone
    assert [d["current_version"] for d in store.list_devices()] == ["1.1.0"]


def test_channels_and_staged_rollout(publish, device, data_dir):
    publish("1.0.0")
    publish("2.0.0", channel="beta")
    publish("1.1.0", rollout=0)
    assert device.update() == EXIT_OK
    assert_runs(device, "1.0.0")  # beta not offered; 1.1.0 at 0% not offered

    admin.main(["--data-dir", str(data_dir), "rollout", "1.1.0", "100"])
    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")


def test_revoked_release_is_not_installed(publish, device, data_dir):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")
    admin.main(["--data-dir", str(data_dir), "revoke", "1.1.0"])
    assert device.update() == EXIT_OK
    assert_runs(device, "1.0.0")


# server problems ------------------------------------------------------------------


def test_server_unreachable_changes_nothing(publish, device):
    publish("1.0.0")
    assert device.update() == EXIT_OK

    dead = f"http://127.0.0.1:{unused_port()}"
    assert device.update("--retries", "2", server=dead) == EXIT_UNREACHABLE
    assert_runs(device, "1.0.0")


def test_corrupted_artifact_is_rejected(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    blob = publish("1.1.0")
    good = blob.read_bytes()
    blob.write_bytes(good.replace(b"1.1.0", b"6.6.6"))  # same size, different bytes

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []  # a bad download is never resumed
    report = latest_report(store)
    assert (report["status"], report["stage"]) == ("failed", "verify")
    assert "sha256 mismatch" in report["error"]


def test_truncated_artifact_is_rejected(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    blob = publish("1.1.0")
    blob.write_bytes(blob.read_bytes()[:10])

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []  # not kept for resume: it can never complete
    report = latest_report(store)
    assert report["stage"] == "download"
    assert "server's file is 10 bytes" in report["error"]


def test_server_file_bigger_than_signed_size_is_refused(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    blob = publish("1.1.0")
    blob.write_bytes(blob.read_bytes() + b"x" * 100_000)

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []
    assert "but the signed release is" in latest_report(store)["error"]


def test_release_signed_with_the_wrong_key_is_refused(tmp_path, publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    generate_keypair(tmp_path / "attacker.key", tmp_path / "attacker.pub")
    publish("1.1.0", key=tmp_path / "attacker.key")

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    report = latest_report(store)
    assert (report["status"], report["stage"]) == ("failed", "verify")
    assert "signature is invalid" in report["error"]


# install failures and rollback ---------------------------------------------------------


@pytest.mark.parametrize("fault", ["after-backup", "after-swap", "health-check"])
def test_install_failure_rolls_back(monkeypatch, publish, device, store, fault):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")

    monkeypatch.setenv(faults.ENV_VAR, fault)
    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.state["last_result"]["outcome"] == "rolled_back"
    report = latest_report(store)
    assert (report["status"], report["stage"]) == ("rolled_back", "install")


def test_failed_first_install_leaves_no_half_installed_file(monkeypatch, publish, device):
    publish("1.0.0")
    monkeypatch.setenv(faults.ENV_VAR, "after-swap")

    assert device.update() == EXIT_FAILED
    assert device.state["version"] == "0.0.0"
    assert device.app_data is None


def test_crash_during_install_is_recovered_on_next_start(publish, device, store):
    """Kill the client right after the swap (like a power cut), then start it again."""
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")

    env = {**os.environ, faults.ENV_VAR: "crash-after-swap"}
    crashed = subprocess.run(
        [sys.executable, "-m", "ota.client", *device.args()],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert crashed.returncode == faults.CRASH_EXIT_CODE
    # Mid-crash: new file is on disk but the state file still says 1.0.0 and "installing".
    assert device.app_data == content_for("1.1.0")
    assert device.state["version"] == "1.0.0"
    assert device.state["pending"]["phase"] == "installing"

    assert device.update() == EXIT_OK  # rolls back first, then installs 1.1.0 cleanly
    assert_runs(device, "1.1.0")
    statuses = [(r["status"], r["stage"]) for r in store.list_reports(limit=2)]
    assert statuses == [("success", ""), ("rolled_back", "recovery")]


# interrupted downloads ------------------------------------------------------------------


def test_dropped_connection_is_resumed_in_the_same_run(monkeypatch, caplog, publish, device):
    publish("1.0.0", BIG)
    monkeypatch.setenv(faults.ENV_VAR, "download-interrupt")

    assert device.update() == EXIT_OK
    assert "resuming download at byte 65536" in caplog.text
    assert device.app_data == BIG


def test_unfinished_download_is_resumed_on_the_next_run(monkeypatch, caplog, publish, device):
    publish("1.0.0", BIG)
    monkeypatch.setenv(faults.ENV_VAR, "download-interrupt")

    assert device.update("--retries", "1") == EXIT_FAILED
    [part] = device.staging_files()
    assert (device.dir / "staging" / part).stat().st_size == 65536
    assert device.state["pending"]["phase"] == "downloading"
    assert device.app_data is None

    monkeypatch.delenv(faults.ENV_VAR)
    assert device.update() == EXIT_OK
    assert "resuming download at byte 65536" in caplog.text
    assert device.app_data == BIG
    assert device.staging_files() == []


def test_leftover_download_of_another_release_is_removed(publish, device):
    publish("1.0.0")
    stale = device.dir / "staging" / f"{'f' * 64}.part"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old junk")

    assert device.update() == EXIT_OK
    assert not stale.exists()


# local problems and the status command -------------------------------------------------------


def test_missing_public_key_is_a_local_error(publish, device, tmp_path):
    publish("1.0.0")
    assert cli_update(device, "--public-key", str(tmp_path / "nope.pub")) == EXIT_LOCAL_ERROR


def test_corrupt_state_file_is_a_local_error(publish, device):
    publish("1.0.0")
    device.dir.mkdir(parents=True)
    (device.dir / "state.json").write_text("{ not json")
    assert device.update() == EXIT_LOCAL_ERROR


def test_status_command(publish, device, capsys):
    publish("1.0.0")
    device.update()
    capsys.readouterr()

    assert cli.main(["status", "--device-dir", str(device.dir)]) == EXIT_OK
    out = capsys.readouterr().out
    assert '"version": "1.0.0"' in out
    assert '"outcome": "updated"' in out


def cli_update(device, *extra):
    args = device.args()
    key_index = args.index("--public-key")
    del args[key_index : key_index + 2]
    return cli.main([*args, *extra])
