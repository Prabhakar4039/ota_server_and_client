"""HTTP API tests through Flask's test client (no network needed)."""

from pathlib import Path

import pytest

from ota.server.app import create_app
from ota.signing import load_public_key, verify_manifest
from tests.conftest import content_for


@pytest.fixture
def client(data_dir):
    return create_app(data_dir).test_client()


def check(client, **params):
    query = {"device_id": "device-001", "current_version": "1.0.0", **params}
    return client.get("/v1/updates", query_string=query)


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_offer_contains_a_signed_manifest(client, publish, keys):
    blob = publish("1.1.0")
    body = check(client).get_json()

    assert body["update_available"] is True
    assert body["manifest"] == {
        "channel": "stable",
        "sha256": blob.name,
        "size": len(content_for("1.1.0")),
        "version": "1.1.0",
    }
    assert body["download_url"] == f"/v1/artifacts/{blob.name}"
    assert verify_manifest(body["manifest"], body["signature"], load_public_key(keys.public))


def test_up_to_date_device_gets_no_offer(client, publish):
    publish("1.1.0")
    assert check(client, current_version="1.1.0").get_json() == {"update_available": False}


def test_channels_are_separate(client, publish):
    publish("2.0.0", channel="beta")
    assert check(client).get_json()["update_available"] is False
    assert check(client, channel="beta").get_json()["manifest"]["version"] == "2.0.0"


def test_revoked_release_is_not_offered(client, publish, store):
    publish("1.1.0")
    store.revoke("1.1.0")
    assert check(client).get_json()["update_available"] is False


def test_update_check_records_the_device(client, store):
    check(client, device_id="kitchen-7", current_version="1.3.0")
    [device] = store.list_devices()
    assert (device["device_id"], device["current_version"], device["channel"]) == (
        "kitchen-7",
        "1.3.0",
        "stable",
    )


@pytest.mark.parametrize(
    "params",
    [
        {"device_id": ""},
        {"device_id": "has space"},
        {"device_id": "x" * 65},
        {"current_version": ""},
        {"current_version": "1.0"},
        {"current_version": "latest"},
        {"channel": "Stable"},
        {"channel": "../etc"},
    ],
)
def test_bad_update_checks_get_a_json_400(client, params):
    resp = check(client, **params)
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "bad_request"


def test_artifact_download(client, publish):
    blob = publish("1.1.0")
    resp = client.get(f"/v1/artifacts/{blob.name}")
    assert resp.status_code == 200
    assert resp.data == content_for("1.1.0")
    assert resp.headers["Accept-Ranges"] == "bytes"


def test_artifact_range_request_for_resume(client, publish):
    blob = publish("1.1.0")
    resp = client.get(f"/v1/artifacts/{blob.name}", headers={"Range": "bytes=10-"})
    assert resp.status_code == 206
    assert resp.data == content_for("1.1.0")[10:]
    assert resp.headers["Content-Range"].startswith("bytes 10-")


@pytest.mark.parametrize("name", ["0" * 64, "not-a-hash", "A" * 64, "..%2f..%2fota.db"])
def test_unknown_or_malformed_artifact_is_404(client, publish, name):
    publish("1.1.0")
    resp = client.get(f"/v1/artifacts/{name}")
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "not_found"


def test_revoked_artifact_cannot_be_downloaded(client, publish, store):
    blob = publish("1.1.0")
    store.revoke("1.1.0")
    assert client.get(f"/v1/artifacts/{blob.name}").status_code == 404


def test_relative_data_dir_serves_artifacts(tmp_path, monkeypatch, publish):
    """Regression test for docs/DEBUG_LOG.md entry 1 (send_file and relative paths)."""
    monkeypatch.chdir(tmp_path)  # the publish fixture writes to tmp_path/var
    blob = publish("1.1.0")
    resp = create_app(Path("var")).test_client().get(f"/v1/artifacts/{blob.name}")
    assert resp.status_code == 200


def test_report_is_stored(client, store):
    resp = client.post(
        "/v1/reports",
        json={
            "device_id": "device-001",
            "from_version": "1.0.0",
            "to_version": "1.1.0",
            "status": "rolled_back",
            "stage": "install",
            "error": "health check failed",
        },
    )
    assert resp.status_code == 201
    [report] = store.list_reports()
    assert report["status"] == "rolled_back"
    assert report["error"] == "health check failed"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"device_id": "d1", "from_version": "1.0.0", "to_version": "1.1.0", "status": "great"},
        {"device_id": "d 1", "from_version": "1.0.0", "to_version": "1.1.0", "status": "success"},
        {"device_id": "d1", "from_version": "1.0", "to_version": "1.1.0", "status": "success"},
        {"device_id": "d1", "from_version": "1.0.0", "to_version": None, "status": "success"},
        {"device_id": "d1", "from_version": "1.0.0", "to_version": "1.1.0", "status": "failed", "error": 5},
        ["not", "an", "object"],
    ],
)
def test_bad_reports_get_a_json_400(client, body):
    resp = client.post("/v1/reports", json=body)
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "bad_request"


def test_report_that_is_not_json_is_rejected(client):
    resp = client.post("/v1/reports", data="hello", content_type="text/plain")
    assert resp.status_code == 400


def test_unknown_route_and_wrong_method_return_json(client):
    assert client.get("/nope").get_json()["error"] == "not_found"
    resp = client.delete("/v1/updates")
    assert resp.status_code == 405
    assert resp.get_json()["error"] == "method_not_allowed"
