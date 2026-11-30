"""HTTP API tests through Flask's test client: seeding, authentication and ownership,
release registration, update selection, artifacts and status reports."""

import hashlib
import logging
import uuid
from pathlib import Path

import pytest

from ota.server.app import create_app
from ota.server.seed import SEED_DEVICES
from ota.signing import load_public_key, verify_manifest
from tests.conftest import MODEL, TENANT, bearer, content_for

SHA_1_1_0 = hashlib.sha256(content_for("1.1.0")).hexdigest()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def as_device(creds):
    def headers(device_id="device-001"):
        return bearer(creds.device_token(device_id))

    return headers


@pytest.fixture
def as_admin(creds):
    return bearer(creds.admin_token)


def next_for(client, headers, device_id="device-001", current="1.0.0"):
    return client.get(
        "/device/next", query_string={"device_id": device_id, "current_version": current}, headers=headers
    )


def status_body(**changes):
    return {
        "report_id": uuid.uuid4().hex,
        "device_id": "device-001",
        "from_version": "1.0.0",
        "to_version": "1.1.0",
        "installed_version": "1.1.0",
        "status": "success",
        **changes,
    }


# seeding ---------------------------------------------------------------------------------


def test_healthz_needs_no_auth(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_three_devices_are_seeded_each_with_its_own_credential(client, as_admin, creds):
    devices = client.get("/devices", headers=as_admin).get_json()
    assert [(d["device_id"], d["tenant"], d["hardware_model"]) for d in devices] == list(SEED_DEVICES)
    assert all("token" not in key for d in devices for key in d)  # no token or hash leaks
    assert len({creds.device_token(device_id) for device_id, _, _ in SEED_DEVICES}) == 3


def test_seeding_happens_only_once(data_dir, creds):
    admin_token = creds.admin_token
    restarted = create_app(data_dir)  # same data dir: like restarting the server
    assert creds.admin_token == admin_token
    resp = restarted.test_client().get("/devices", headers=bearer(admin_token))
    assert resp.status_code == 200
    assert len(resp.get_json()) == 3


# authentication and ownership ------------------------------------------------------------

ADMIN_ROUTES = [
    ("get", "/releases"),
    ("post", "/releases"),
    ("patch", "/releases/1"),
    ("get", "/devices"),
    ("get", "/reports"),
]
DEVICE_ROUTES = [
    ("get", "/device/next?device_id=device-001&current_version=1.0.0"),
    ("get", f"/artifacts/{SHA_1_1_0}"),
    ("post", "/device/status"),
]


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
@pytest.mark.parametrize("who", ["no-token", "wrong-token", "device-token"])
def test_admin_routes_need_the_admin_token(client, creds, method, path, who):
    headers = {
        "no-token": {},
        "wrong-token": bearer("not-a-real-token"),
        "device-token": bearer(creds.device_token("device-001")),
    }[who]
    resp = getattr(client, method)(path, headers=headers, json={})
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"].startswith("Bearer")
    assert resp.get_json()["error"] == "unauthorized"


@pytest.mark.parametrize(("method", "path"), DEVICE_ROUTES)
@pytest.mark.parametrize("who", ["no-token", "wrong-token", "admin-token", "no-bearer-prefix"])
def test_device_routes_need_a_device_token(client, creds, method, path, who):
    headers = {
        "no-token": {},
        "wrong-token": bearer("not-a-real-token"),
        "admin-token": bearer(creds.admin_token),
        "no-bearer-prefix": {"Authorization": creds.device_token("device-001")},
    }[who]
    resp = getattr(client, method)(path, headers=headers, json=status_body())
    assert resp.status_code == 401
    assert resp.get_json()["error"] == "unauthorized"


def test_device_cannot_check_updates_as_another_device(client, as_device):
    resp = next_for(client, as_device("device-001"), device_id="device-002")
    assert resp.status_code == 403
    assert resp.get_json()["error"] == "forbidden"


def test_device_cannot_report_as_another_device(client, as_device, store):
    resp = client.post("/device/status", json=status_body(device_id="device-002"), headers=as_device("device-001"))
    assert resp.status_code == 403
    assert store.list_reports() == []


# releases (admin) -------------------------------------------------------------------------


def test_create_release(client, register, as_admin):
    resp = register(client, "1.1.0")
    assert resp.status_code == 201
    body = resp.get_json()
    assert resp.headers["Location"] == f"/releases/{body['id']}"
    assert (body["tenant"], body["hardware_model"], body["version"]) == (TENANT, MODEL, "1.1.0")
    assert (body["rollout"], body["revoked"], body["sha256"]) == (100, False, SHA_1_1_0)
    listed = client.get("/releases", headers=as_admin).get_json()
    assert [r["version"] for r in listed] == ["1.1.0"]


def test_duplicate_release_is_409_but_other_targets_may_reuse_the_version(client, register):
    assert register(client, "1.1.0").status_code == 201
    duplicate = register(client, "1.1.0")
    assert duplicate.status_code == 409
    assert duplicate.get_json()["error"] == "conflict"
    assert register(client, "1.1.0", model="thermo-v2").status_code == 201
    assert register(client, "1.1.0", tenant="globex").status_code == 201


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tenant": "ACME"}, "tenant"),
        ({"tenant": ""}, "tenant"),
        ({"hardware_model": "thermo v1"}, "hardware_model"),
        ({"version": "1.1"}, "version"),
        ({"sha256": "xyz"}, "sha256"),
        ({"size": 0}, "size"),
        ({"size": "47"}, "size"),
        ({"rollout": 101}, "rollout"),
        ({"rollout": -1}, "rollout"),
        ({"rollout": True}, "rollout"),
        ({"rollout": 50.5}, "rollout"),
        ({"signature": "not base64!"}, "signature"),
        ({"signature": "c2hvcnQ="}, "signature"),
        ({"notes": 5}, "notes"),
    ],
)
def test_invalid_release_is_400(client, register, overrides, message):
    resp = register(client, "1.1.0", overrides=overrides)
    assert resp.status_code == 400
    assert message in resp.get_json()["message"]


def test_release_body_must_be_a_json_object(client, as_admin):
    resp = client.post("/releases", data="hello", content_type="text/plain", headers=as_admin)
    assert resp.status_code == 400


def test_server_handles_valid_request_after_malformed_request(client, register, as_admin):
    malformed = client.post(
        "/releases", data="{not-json", content_type="application/json", headers=as_admin
    )
    assert malformed.status_code == 400
    assert malformed.get_json()["error"] == "bad_request"

    # A valid request immediately afterwards proves the malformed body did not kill the app.
    valid = register(client, "1.1.0")
    assert valid.status_code == 201
    assert valid.get_json()["version"] == "1.1.0"


def test_release_without_a_stored_artifact_is_422(client, register):
    resp = register(client, "1.1.0", store_file=False)
    assert resp.status_code == 422
    assert resp.get_json()["error"] == "artifact_missing"


def test_release_that_does_not_match_its_artifact_is_422(client, register):
    resp = register(client, "1.1.0", overrides={"size": 999})
    assert resp.status_code == 422
    assert resp.get_json()["error"] == "artifact_mismatch"


def test_patch_rollout_and_revoke(client, register, as_admin):
    release = register(client, "1.1.0").get_json()
    resp = client.patch(f"/releases/{release['id']}", json={"rollout": 25}, headers=as_admin)
    assert resp.status_code == 200
    assert resp.get_json()["rollout"] == 25
    resp = client.patch(f"/releases/{release['id']}", json={"revoked": True}, headers=as_admin)
    assert resp.get_json()["revoked"] is True


@pytest.mark.parametrize(
    "body", [{}, {"rollout": 101}, {"rollout": "50"}, {"revoked": "yes"}, {"version": "2.0.0"}, {"rollout": 10, "x": 1}]
)
def test_invalid_patch_is_400(client, register, as_admin, body):
    release = register(client, "1.1.0").get_json()
    assert client.patch(f"/releases/{release['id']}", json=body, headers=as_admin).status_code == 400


def test_patch_unknown_release_is_404(client, as_admin):
    assert client.patch("/releases/999", json={"rollout": 5}, headers=as_admin).status_code == 404


# /device/next -----------------------------------------------------------------------------


def test_offer_contains_a_signed_manifest(client, register, as_device, keys):
    register(client, "1.1.0")
    resp = next_for(client, as_device())
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["manifest"] == {
        "hardware_model": MODEL,
        "sha256": SHA_1_1_0,
        "size": len(content_for("1.1.0")),
        "tenant": TENANT,
        "version": "1.1.0",
    }
    assert body["download_url"] == f"/artifacts/{SHA_1_1_0}"
    assert verify_manifest(body["manifest"], body["signature"], load_public_key(keys.public))


def test_no_update_is_204_with_an_empty_body(client, register, as_device):
    register(client, "1.1.0")
    resp = next_for(client, as_device(), current="1.1.0")
    assert resp.status_code == 204
    assert resp.data == b""


def test_releases_are_matched_on_tenant_and_model(client, register, as_device):
    register(client, "1.1.0")  # acme / thermo-v1
    assert next_for(client, as_device("device-001")).status_code == 200  # acme / thermo-v1
    assert next_for(client, as_device("device-002"), device_id="device-002").status_code == 204  # acme / thermo-v2
    assert next_for(client, as_device("device-003"), device_id="device-003").status_code == 204  # globex / thermo-v1


def test_each_device_gets_the_release_for_its_own_model(client, register, as_device):
    register(client, "2.0.0", model="thermo-v2")
    register(client, "1.5.0", tenant="globex")

    def offered(device_id):
        return next_for(client, as_device(device_id), device_id=device_id).get_json()["manifest"]["version"]

    assert offered("device-002") == "2.0.0"
    assert offered("device-003") == "1.5.0"
    assert next_for(client, as_device("device-001")).status_code == 204


def test_revoked_release_is_not_offered(client, register, as_admin, as_device):
    release = register(client, "1.1.0").get_json()
    client.patch(f"/releases/{release['id']}", json={"revoked": True}, headers=as_admin)
    assert next_for(client, as_device()).status_code == 204


def test_update_check_records_the_reported_version(client, as_device, store):
    next_for(client, as_device(), current="1.3.0")
    record = store.get_device("device-001")
    assert record.current_version == "1.3.0"
    assert record.last_seen is not None


@pytest.mark.parametrize(
    "query", [{"current_version": "1.0"}, {"current_version": ""}, {"device_id": ""}, {"device_id": "has space"}]
)
def test_bad_update_checks_are_400(client, as_device, query):
    params = {"device_id": "device-001", "current_version": "1.0.0", **query}
    resp = client.get("/device/next", query_string=params, headers=as_device())
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "bad_request"


# artifacts --------------------------------------------------------------------------------


def test_artifact_download_and_range_request(client, register, as_device):
    register(client, "1.1.0")
    full = client.get(f"/artifacts/{SHA_1_1_0}", headers=as_device())
    assert full.status_code == 200
    assert full.data == content_for("1.1.0")
    assert full.headers["Accept-Ranges"] == "bytes"

    part = client.get(f"/artifacts/{SHA_1_1_0}", headers={**as_device(), "Range": "bytes=10-"})
    assert part.status_code == 206
    assert part.data == content_for("1.1.0")[10:]
    assert part.headers["Content-Range"].startswith("bytes 10-")


def test_devices_of_other_tenants_or_models_cannot_download_it(client, register, as_device):
    register(client, "1.1.0")
    assert client.get(f"/artifacts/{SHA_1_1_0}", headers=as_device("device-002")).status_code == 404
    assert client.get(f"/artifacts/{SHA_1_1_0}", headers=as_device("device-003")).status_code == 404


def test_revoked_artifact_cannot_be_downloaded(client, register, as_admin, as_device):
    release = register(client, "1.1.0").get_json()
    client.patch(f"/releases/{release['id']}", json={"revoked": True}, headers=as_admin)
    assert client.get(f"/artifacts/{SHA_1_1_0}", headers=as_device()).status_code == 404


@pytest.mark.parametrize("name", ["0" * 64, "not-a-hash", "A" * 64, "..%2f..%2fota.db"])
def test_unknown_or_malformed_artifact_is_404(client, register, as_device, name):
    register(client, "1.1.0")
    resp = client.get(f"/artifacts/{name}", headers=as_device())
    assert resp.status_code == 404


def test_relative_data_dir_serves_artifacts(tmp_path, monkeypatch, register, as_device):
    """Regression test for docs/DEBUG_LOG.md entry 1 (send_file and relative paths)."""
    monkeypatch.chdir(tmp_path)  # the data_dir fixture is tmp_path/var
    relative_client = create_app(Path("var")).test_client()
    assert register(relative_client, "1.1.0").status_code == 201
    assert relative_client.get(f"/artifacts/{SHA_1_1_0}", headers=as_device()).status_code == 200


# /device/status ---------------------------------------------------------------------------


def test_status_report_is_stored_and_updates_the_device(client, as_device, as_admin, store):
    body = status_body(status="rolled_back", installed_version="1.0.0", stage="install", error="boom")
    resp = client.post("/device/status", json=body, headers=as_device())
    assert resp.status_code == 201
    record = store.get_device("device-001")
    assert (record.current_version, record.last_status) == ("1.0.0", "rolled_back")
    [report] = client.get("/reports", query_string={"device_id": "device-001"}, headers=as_admin).get_json()
    assert (report["status"], report["stage"], report["error"]) == ("rolled_back", "install", "boom")


def test_a_repeated_report_is_stored_once(client, as_device, store):
    body = status_body()
    assert client.post("/device/status", json=body, headers=as_device()).status_code == 201
    again = client.post("/device/status", json=body, headers=as_device())
    assert again.status_code == 200
    assert again.get_json() == {"saved": False, "duplicate": True}
    assert len(store.list_reports()) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"report_id": "short"},
        {"report_id": None},
        {"device_id": None},
        {"from_version": "1.0"},
        {"installed_version": None},
        {"status": "great"},
        {"error": 5},
    ],
)
def test_bad_reports_are_400(client, as_device, changes):
    resp = client.post("/device/status", json=status_body(**changes), headers=as_device())
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "bad_request"


def test_report_that_is_not_json_is_400(client, as_device):
    resp = client.post("/device/status", data="hello", content_type="text/plain", headers=as_device())
    assert resp.status_code == 400


# general ----------------------------------------------------------------------------------


def test_unknown_route_and_wrong_method_return_json(client):
    assert client.get("/nope").get_json()["error"] == "not_found"
    resp = client.delete("/device/next")
    assert resp.status_code == 405
    assert resp.get_json()["error"] == "method_not_allowed"


def test_oversized_body_is_413(client, as_admin):
    resp = client.post("/releases", data="{" + " " * 70_000 + "}", content_type="application/json", headers=as_admin)
    assert resp.status_code == 413


def test_credentials_never_appear_in_the_request_log(client, register, creds, as_device, caplog):
    caplog.set_level(logging.INFO, logger="ota.server")
    register(client, "1.1.0")
    next_for(client, as_device())
    next_for(client, bearer("a-wrong-token-value"))
    client.post("/device/status", json=status_body(), headers=as_device())
    client.post("/device/status", data="not-json", content_type="application/json", headers=as_device())

    secrets = [creds.admin_token, "a-wrong-token-value"] + [creds.device_token(d) for d, _, _ in SEED_DEVICES]
    assert not any(secret in caplog.text for secret in secrets)
    assert "GET /device/next -> 200 [device-001]" in caplog.text
    assert "GET /device/next -> 401 [anonymous]" in caplog.text
    assert "API error 400 bad_request on POST /device/status [device-001]" in caplog.text
    assert "body must be a JSON object" in caplog.text
    # Request bodies are not part of the diagnostic record, even on malformed requests.
    assert "not-json" not in caplog.text


def test_unexpected_server_error_is_logged_without_leaking_exception_details(app, caplog):
    """Unexpected failures get a useful server-side diagnostic and a safe client response."""
    secret_detail = "private-token-like-value-from-an-exception"

    def fail_unexpectedly():
        raise RuntimeError(secret_detail)

    # Register before the first request to this app; this route exists only in this test.
    app.add_url_rule("/_test/unexpected-error", view_func=fail_unexpectedly)
    caplog.set_level(logging.ERROR, logger="ota.server")

    response = app.test_client().get("/_test/unexpected-error")

    assert response.status_code == 500
    assert response.get_json() == {
        "error": "internal_server_error",
        "message": "an unexpected server error occurred",
    }
    assert "Unhandled server error (RuntimeError) on GET /_test/unexpected-error" in caplog.text
    assert secret_detail not in caplog.text
    assert secret_detail not in response.get_data(as_text=True)
