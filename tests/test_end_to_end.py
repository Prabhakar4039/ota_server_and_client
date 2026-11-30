"""Whole-system tests: real server over HTTP, real device folders, real admin CLI.

Each failure test checks the same promise: the device keeps running a complete, verified
version, the state file agrees with what is on disk, and the server hears what happened.
"""

import os
import subprocess
import sys

import pytest

from ota.client import cli, faults
from ota.client.cli import EXIT_FAILED, EXIT_LOCAL_ERROR, EXIT_OK, EXIT_UNREACHABLE
from ota.signing import generate_keypair
from tests.conftest import MODEL, REPO_ROOT, TENANT, Device, big_content_for, content_for, unused_port


def assert_runs(device, version):
    assert device.state["version"] == version
    assert device.state["pending"] is None
    assert device.app_data == content_for(version)
    assert not (device.dir / "app.data.prev").exists()


def latest_report(store):
    return store.list_reports(limit=1)[0]


def crash_mid_activation(device):
    """Run the client in a real subprocess and kill it right after the swap (power cut)."""
    env = {**os.environ, faults.ENV_VAR: "crash-after-swap"}
    return subprocess.run(
        [sys.executable, "-m", "ota.client", *device.args()], cwd=REPO_ROOT, env=env, capture_output=True, timeout=60
    )


# happy path -------------------------------------------------------------------------------


def test_fresh_device_installs_the_newest_release(publish, device, store):
    publish("1.0.0")
    publish("1.1.0")

    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")
    assert device.state["previous_version"] == "0.0.0"
    assert device.staging_files() == []
    assert device.state["outbox"] == []
    assert latest_report(store)["status"] == "success"
    assert store.get_device("device-001").current_version == "1.1.0"


def test_update_then_up_to_date(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")
    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")
    assert device.state["previous_version"] == "1.0.0"

    assert device.update() == EXIT_OK  # 204: nothing new
    assert device.state["last_result"]["outcome"] == "updated"  # a no-op run leaves it alone
    assert len(store.list_reports()) == 2


def test_devices_only_get_releases_for_their_own_tenant_and_model(publish, make_device):
    publish("1.1.0")  # acme / thermo-v1
    publish("2.0.0", model="thermo-v2")  # acme / thermo-v2
    publish("3.0.0", tenant="globex")  # globex / thermo-v1

    expected = {"device-001": "1.1.0", "device-002": "2.0.0", "device-003": "3.0.0"}
    for device_id, version in expected.items():
        device = make_device(device_id)
        assert device.update() == EXIT_OK
        assert_runs(device, version)


def test_wrong_tenant_or_model_release_is_never_installed(publish, make_device):
    publish("9.0.0", tenant="globex", model="thermo-v2")  # no seeded device is globex/thermo-v2
    for device_id in ("device-001", "device-002", "device-003"):
        device = make_device(device_id)
        assert device.update() == EXIT_OK
        assert device.state["version"] == "0.0.0"
        assert device.app_data is None


def test_staged_rollout_and_revoke(publish, device, admin_cli):
    publish("1.0.0")
    publish("1.1.0", rollout=0)
    assert device.update() == EXIT_OK
    assert_runs(device, "1.0.0")  # 1.1.0 at 0% is not offered

    admin_cli("rollout", "1.1.0", "100", "--tenant", TENANT, "--model", MODEL)
    publish("1.2.0")
    admin_cli("revoke", "1.2.0", "--tenant", TENANT, "--model", MODEL)
    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")  # rollout raised; 1.2.0 revoked


# server and download problems ---------------------------------------------------------------


def test_server_unreachable_changes_nothing(publish, device):
    publish("1.0.0")
    assert device.update() == EXIT_OK

    dead = f"http://127.0.0.1:{unused_port()}"
    assert device.update("--retries", "2", server=dead) == EXIT_UNREACHABLE
    assert_runs(device, "1.0.0")


def test_corrupted_artifact_is_rejected(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    artifact = publish("1.1.0")
    artifact.write_bytes(artifact.read_bytes().replace(b"1.1.0", b"6.6.6"))  # same size, other bytes

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []  # a bad download is never resumed
    report = latest_report(store)
    assert (report["status"], report["stage"]) == ("failed", "verify")
    assert "sha256 mismatch" in report["error"]


def test_truncated_artifact_is_rejected(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    artifact = publish("1.1.0")
    artifact.write_bytes(artifact.read_bytes()[:10])

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []  # not kept for resume: it can never complete
    report = latest_report(store)
    assert report["stage"] == "download"
    assert "server's file is 10 bytes" in report["error"]


def test_server_file_bigger_than_signed_size_is_refused(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    artifact = publish("1.1.0")
    artifact.write_bytes(artifact.read_bytes() + b"x" * 100_000)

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


# credentials ------------------------------------------------------------------------------


def test_wrong_token_is_rejected_and_nothing_changes(publish, device, store, caplog):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")
    device.set_identity(token="this-is-not-the-right-token")

    assert device.update() == EXIT_LOCAL_ERROR
    assert_runs(device, "1.0.0")
    assert "HTTP 401" in caplog.text


def test_another_devices_token_is_refused(publish, device, creds, caplog):
    publish("1.0.0")
    device.set_identity(token=creds.device_token("device-002"))  # claims device-001, proves device-002

    assert device.update() == EXIT_LOCAL_ERROR
    assert device.state["version"] == "0.0.0"
    assert "HTTP 403" in caplog.text


def test_unprovisioned_device_is_a_local_error(tmp_path, server_url, keys):
    unprovisioned = Device("device-001", tmp_path / "blank", server_url)
    assert unprovisioned.update() == EXIT_LOCAL_ERROR


def test_missing_public_key_is_a_local_error(publish, device):
    publish("1.0.0")
    (device.dir / "signing.pub").unlink()
    assert device.update() == EXIT_LOCAL_ERROR


def test_corrupt_state_file_is_a_local_error(publish, device):
    publish("1.0.0")
    (device.dir / "state.json").write_text("{ not json")
    assert device.update() == EXIT_LOCAL_ERROR


# health check before activation --------------------------------------------------------------


def test_broken_build_is_rejected_before_activation(publish, device, store, caplog):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0", content_for("1.0.9"))  # signed as 1.1.0, but the build inside says 1.0.9

    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.staging_files() == []
    assert "activating 1.1.0" not in caplog.text  # never reached activation
    report = latest_report(store)
    assert (report["status"], report["stage"], report["installed_version"]) == ("failed", "health", "1.0.0")


def test_injected_health_check_failure_never_activates(monkeypatch, publish, device, caplog):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")

    monkeypatch.setenv(faults.ENV_VAR, "health-check")
    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert "activating 1.1.0" not in caplog.text
    assert device.state["last_result"]["stage"] == "health"


# activation failures and rollback ------------------------------------------------------------


@pytest.mark.parametrize("fault", ["after-backup", "after-swap"])
def test_activation_failure_rolls_back(monkeypatch, publish, device, store, fault):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")

    monkeypatch.setenv(faults.ENV_VAR, fault)
    assert device.update() == EXIT_FAILED
    assert_runs(device, "1.0.0")
    assert device.state["last_result"]["outcome"] == "rolled_back"
    report = latest_report(store)
    assert (report["status"], report["stage"], report["installed_version"]) == ("rolled_back", "install", "1.0.0")


def test_failed_first_install_leaves_no_half_installed_file(monkeypatch, publish, device):
    publish("1.0.0")
    monkeypatch.setenv(faults.ENV_VAR, "after-swap")

    assert device.update() == EXIT_FAILED
    assert device.state["version"] == "0.0.0"
    assert device.app_data is None


def test_crash_during_activation_is_recovered_on_next_start(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")

    crashed = crash_mid_activation(device)
    assert crashed.returncode == faults.CRASH_EXIT_CODE
    # Mid-crash: the new file is on disk but the state file still says 1.0.0 and "installing".
    assert device.app_data == content_for("1.1.0")
    assert device.state["version"] == "1.0.0"
    assert device.state["pending"]["phase"] == "installing"

    assert device.update() == EXIT_OK  # rolls back first, then installs 1.1.0 cleanly
    assert_runs(device, "1.1.0")
    statuses = [(r["status"], r["stage"]) for r in store.list_reports(limit=2)]
    assert statuses == [("success", ""), ("rolled_back", "recovery")]


# status report retry ----------------------------------------------------------------------


def test_failed_report_is_queued_and_sent_on_the_next_run(monkeypatch, publish, device, store):
    publish("1.0.0")
    monkeypatch.setenv(faults.ENV_VAR, "report-send")

    assert device.update() == EXIT_OK  # the install itself succeeded
    assert_runs(device, "1.0.0")
    [queued] = device.state["outbox"]
    assert (queued["status"], queued["installed_version"]) == ("success", "1.0.0")
    assert store.list_reports() == []
    assert store.get_device("device-001").current_version == "0.0.0"  # server has not heard yet

    monkeypatch.delenv(faults.ENV_VAR)
    assert device.update() == EXIT_OK
    assert device.state["outbox"] == []
    [report] = store.list_reports()
    assert report["report_id"] == queued["report_id"]  # the same report, sent once
    assert store.get_device("device-001").current_version == "1.0.0"


def test_report_made_while_the_server_is_down_is_delivered_later(publish, device, store):
    publish("1.0.0")
    assert device.update() == EXIT_OK
    publish("1.1.0")
    assert crash_mid_activation(device).returncode == faults.CRASH_EXIT_CODE

    # Restart while the server is unreachable: recovery happens, its report is queued.
    dead = f"http://127.0.0.1:{unused_port()}"
    assert device.update("--retries", "1", server=dead) == EXIT_UNREACHABLE
    assert_runs(device, "1.0.0")
    [queued] = device.state["outbox"]
    assert (queued["status"], queued["stage"]) == ("rolled_back", "recovery")

    # Server back: the queued report goes first, then the update proceeds.
    assert device.update() == EXIT_OK
    assert_runs(device, "1.1.0")
    assert device.state["outbox"] == []
    statuses = [(r["status"], r["stage"]) for r in store.list_reports(limit=2)]
    assert statuses == [("success", ""), ("rolled_back", "recovery")]


# interrupted downloads ----------------------------------------------------------------------


def test_dropped_connection_is_resumed_in_the_same_run(monkeypatch, caplog, publish, device):
    publish("1.0.0", big_content_for("1.0.0"))
    monkeypatch.setenv(faults.ENV_VAR, "download-interrupt")

    assert device.update() == EXIT_OK
    assert "resuming download at byte 65536" in caplog.text
    assert device.app_data == big_content_for("1.0.0")


def test_unfinished_download_is_resumed_on_the_next_run(monkeypatch, caplog, publish, device):
    publish("1.0.0", big_content_for("1.0.0"))
    monkeypatch.setenv(faults.ENV_VAR, "download-interrupt")

    assert device.update("--retries", "1") == EXIT_FAILED
    [part] = device.staging_files()
    assert (device.dir / "staging" / part).stat().st_size == 65536
    assert device.state["pending"]["phase"] == "downloading"
    assert device.app_data is None

    monkeypatch.delenv(faults.ENV_VAR)
    assert device.update() == EXIT_OK
    assert "resuming download at byte 65536" in caplog.text
    assert device.app_data == big_content_for("1.0.0")
    assert device.staging_files() == []


def test_leftover_download_of_another_release_is_removed(publish, device):
    publish("1.0.0")
    stale = device.dir / "staging" / f"{'f' * 64}.part"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old junk")

    assert device.update() == EXIT_OK
    assert not stale.exists()


# status command ---------------------------------------------------------------------------


def test_status_command(publish, device, capsys):
    publish("1.0.0")
    device.update()
    capsys.readouterr()

    assert cli.main(["status", "--device-dir", str(device.dir)]) == EXIT_OK
    out = capsys.readouterr().out
    assert '"device_id": "device-001"' in out
    assert '"tenant": "acme"' in out
    assert '"version": "1.0.0"' in out
    assert '"unsent_reports": 0' in out
    assert "token" not in out
