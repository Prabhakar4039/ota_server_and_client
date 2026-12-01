"""HTTP API of the update server.

    GET   /healthz                   liveness check                          (no auth)

  Device endpoints: Authorization: Bearer <device token>
    GET   /device/next               newer release for me?  200 offer | 204 nothing new
    GET   /artifacts/<sha256>        download an update file (HTTP Range supported)
    POST  /device/status             report the result of an update attempt

  Admin endpoints: Authorization: Bearer <admin token>
    POST  /releases                  register a release whose artifact is already stored
    GET   /releases                  list releases
    PATCH /releases/<id>             change the rollout percentage or revoke
    GET   /devices                   list devices
    GET   /reports                   list status reports

Every error is JSON: {"error": "<code>", "message": "<what went wrong>"}.
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import logging
import os
import socketserver
from pathlib import Path

from flask import Flask, Response, g, jsonify, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.serving import ThreadedWSGIServer

from ota.fileutil import sha256_file
from ota.server.auth import bearer_token, hash_token
from ota.server.seed import SEED_DEVICES, ensure_seeded
from ota.server.selection import choose_release
from ota.server.store import ADMIN_TOKEN_SETTING, REPORT_STATUSES, Device, DuplicateReleaseError, Store
from ota.signing import is_signature_format
from ota.validation import (
    DEVICE_ID_RE,
    MODEL_RE,
    REPORT_ID_RE,
    SHA256_RE,
    TENANT_RE,
    is_percent,
    matches,
)
from ota.versions import is_valid_version

log = logging.getLogger("ota.server")

MAX_ERROR_LENGTH = 1000
MAX_NOTES_LENGTH = 500


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def bad_request(message: str) -> ApiError:
    return ApiError(400, "bad_request", message)


def create_app(data_dir: Path) -> Flask:
    # Absolute on purpose: Flask's send_file() resolves relative paths against the package
    # folder, not the working directory (see docs/DEBUG_LOG.md, entry 1).
    data_dir = Path(data_dir).resolve()
    store = Store(data_dir / "ota.db")
    artifact_dir = data_dir / "artifacts"
    credentials_dir = data_dir / "credentials"
    if ensure_seeded(store, credentials_dir):
        log.info(
            "new database: seeded %d devices and an admin token; credentials written to %s",
            len(SEED_DEVICES),
            credentials_dir,
        )

    app = Flask(__name__)
    app.config["OTA_STORE"] = store
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # request bodies are small JSON documents

    # --- errors and request log -------------------------------------------------------

    @app.errorhandler(ApiError)
    def handle_api_error(exc: ApiError):
        resp = jsonify(error=exc.code, message=exc.message)
        resp.status_code = exc.status
        if exc.status == 401:
            resp.headers["WWW-Authenticate"] = 'Bearer realm="ota"'
        return resp

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        code = (exc.name or "error").lower().replace(" ", "_")
        resp = jsonify(error=code, message=exc.description or "")
        resp.status_code = exc.code or 500
        return resp

    @app.after_request
    def log_request(resp: Response) -> Response:
        # Method, path, status and who: never headers or bodies, which carry credentials.
        log.info("%s %s -> %d [%s]", request.method, request.path, resp.status_code, g.get("actor", "anonymous"))
        return resp

    # --- helpers ----------------------------------------------------------------------

    def current_device() -> Device:
        token = bearer_token(request)
        device = store.device_for_token(hash_token(token)) if token else None
        if device is None:
            raise ApiError(401, "unauthorized", "a valid device token is required")
        g.actor = device.device_id
        return device

    def require_admin() -> None:
        token = bearer_token(request)
        expected = store.get_setting(ADMIN_TOKEN_SETTING)
        if not token or expected is None or not hmac.compare_digest(hash_token(token), expected):
            raise ApiError(401, "unauthorized", "a valid admin token is required")
        g.actor = "admin"

    def check_ownership(device: Device, claimed: object) -> None:
        if not matches(DEVICE_ID_RE, claimed):
            raise bad_request("device_id is missing or invalid")
        if claimed != device.device_id:
            raise ApiError(403, "forbidden", f"this token does not belong to device {claimed}")

    def json_body() -> dict:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise bad_request("body must be a JSON object")
        return body

    def target_filter() -> tuple[str | None, str | None]:
        tenant = request.args.get("tenant")
        model = request.args.get("hardware_model")
        if tenant is not None and not matches(TENANT_RE, tenant):
            raise bad_request("invalid tenant")
        if model is not None and not matches(MODEL_RE, model):
            raise bad_request("invalid hardware_model")
        return tenant, model

    # --- public -----------------------------------------------------------------------

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    # --- admin ------------------------------------------------------------------------

    @app.post("/releases")
    def create_release():
        require_admin()
        body = json_body()
        tenant = body.get("tenant")
        model = body.get("hardware_model")
        version = body.get("version")
        sha256 = body.get("sha256")
        size = body.get("size")
        signature = body.get("signature")
        rollout = body.get("rollout", 100)
        notes = body.get("notes", "")

        if not matches(TENANT_RE, tenant):
            raise bad_request("tenant must be 1-32 characters: lowercase letters, digits or -")
        if not matches(MODEL_RE, model):
            raise bad_request("hardware_model must be 1-48 characters: letters, digits, . _ -")
        if not is_valid_version(version):
            raise bad_request("version must look like MAJOR.MINOR.PATCH, e.g. 1.0.0")
        if not matches(SHA256_RE, sha256):
            raise bad_request("sha256 must be 64 lowercase hex characters")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise bad_request("size must be a positive integer")
        if not is_percent(rollout):
            raise bad_request("rollout must be an integer from 0 to 100")
        if not is_signature_format(signature):
            raise bad_request("signature must be a base64-encoded Ed25519 signature")
        if not isinstance(notes, str) or len(notes) > MAX_NOTES_LENGTH:
            raise bad_request(f"notes must be a string of at most {MAX_NOTES_LENGTH} characters")

        if store.find_release(tenant, model, version) is not None:
            raise ApiError(409, "conflict", f"version {version} is already published for {tenant}/{model}")

        # The artifact is stored first by a local command; the API only registers it, after
        # checking that the stored bytes really are what the request describes.
        artifact = artifact_dir / sha256
        if not artifact.is_file():
            raise ApiError(
                422,
                "artifact_missing",
                f"artifact {sha256} is not in the artifact store; store the file first "
                "(python -m ota.admin publish does both steps)",
            )
        if artifact.stat().st_size != size or sha256_file(artifact) != sha256:
            raise ApiError(422, "artifact_mismatch", "the stored artifact does not match sha256 and size")

        manifest = {"hardware_model": model, "sha256": sha256, "size": size, "tenant": tenant, "version": version}
        try:
            release = store.add_release(
                tenant=tenant,
                hardware_model=model,
                version=version,
                sha256=sha256,
                size=size,
                manifest=manifest,
                signature=signature,
                rollout=rollout,
                notes=notes,
            )
        except DuplicateReleaseError as exc:  # lost a race with an identical request
            raise ApiError(409, "conflict", str(exc)) from exc

        log.info("release %s registered for %s/%s at %d%% (id %d)", version, tenant, model, rollout, release.id)
        resp = jsonify(release.to_json())
        resp.status_code = 201
        resp.headers["Location"] = f"/releases/{release.id}"
        return resp

    @app.get("/releases")
    def list_releases():
        require_admin()
        tenant, model = target_filter()
        return jsonify([release.to_json() for release in store.list_releases(tenant, model)])

    @app.patch("/releases/<int:release_id>")
    def update_release(release_id: int):
        require_admin()
        body = json_body()
        if not body or set(body) - {"rollout", "revoked"}:
            raise bad_request("body must contain rollout and/or revoked, and nothing else")
        if "rollout" in body and not is_percent(body["rollout"]):
            raise bad_request("rollout must be an integer from 0 to 100")
        if "revoked" in body and not isinstance(body["revoked"], bool):
            raise bad_request("revoked must be true or false")
        if store.get_release(release_id) is None:
            raise ApiError(404, "not_found", f"no release with id {release_id}")
        release = store.update_release(release_id, rollout=body.get("rollout"), revoked=body.get("revoked"))
        log.info("release %d updated: %s", release_id, body)
        return jsonify(release.to_json())

    @app.get("/devices")
    def list_devices():
        require_admin()
        return jsonify([device.to_json() for device in store.list_devices()])

    @app.get("/reports")
    def list_reports():
        require_admin()
        device_id = request.args.get("device_id")
        limit = request.args.get("limit", "50")
        if device_id is not None and not matches(DEVICE_ID_RE, device_id):
            raise bad_request("invalid device_id")
        if not limit.isdigit() or not 1 <= int(limit) <= 500:
            raise bad_request("limit must be a number from 1 to 500")
        return jsonify(store.list_reports(device_id, int(limit)))

    # --- devices ----------------------------------------------------------------------

    @app.get("/device/next")
    def next_update():
        device = current_device()
        check_ownership(device, request.args.get("device_id", ""))
        current = request.args.get("current_version", "")
        if not is_valid_version(current):
            raise bad_request("current_version must look like MAJOR.MINOR.PATCH, e.g. 1.0.0")

        store.touch_device(device.device_id, current)
        release = choose_release(store.list_releases(device.tenant, device.hardware_model), device, current)
        if release is None:
            log.info("%s (%s/%s) on %s: no update", device.device_id, device.tenant, device.hardware_model, current)
            return Response(status=204)

        log.info(
            "%s (%s/%s) on %s: offering %s",
            device.device_id,
            device.tenant,
            device.hardware_model,
            current,
            release.version,
        )
        return jsonify(
            release_id=release.id,
            manifest=release.manifest,
            signature=release.signature,
            download_url=f"/artifacts/{release.sha256}",
        )

    @app.get("/artifacts/<sha256>")
    def download_artifact(sha256: str):
        device = current_device()
        # Validate before touching the filesystem: only 64 hex characters can reach a path. A
        # device only sees artifacts of active releases for its own tenant and model.
        if not matches(SHA256_RE, sha256) or not store.is_artifact_available(
            sha256, device.tenant, device.hardware_model
        ):
            raise ApiError(404, "not_found", "no such artifact")
        path = artifact_dir / sha256
        if not path.is_file():
            log.error("artifact %s is registered but missing from %s", sha256, artifact_dir)
            raise ApiError(404, "not_found", "no such artifact")
        # conditional=True turns on HTTP Range support, which the client uses to resume.
        return send_file(
            path,
            mimetype="application/octet-stream",
            conditional=True,
            etag=sha256,
            download_name=f"{sha256}.bin",
        )

    @app.post("/device/status")
    def report_status():
        device = current_device()
        body = json_body()
        check_ownership(device, body.get("device_id"))

        report_id = body.get("report_id")
        versions = {key: body.get(key) for key in ("from_version", "to_version", "installed_version")}
        status = body.get("status")
        stage = body.get("stage", "")
        error = body.get("error", "")

        if not matches(REPORT_ID_RE, report_id):
            raise bad_request("report_id must be 32 lowercase hex characters")
        for key, value in versions.items():
            if not is_valid_version(value):
                raise bad_request(f"{key} must look like MAJOR.MINOR.PATCH, e.g. 1.0.0")
        if status not in REPORT_STATUSES:
            raise bad_request(f"status must be one of {', '.join(REPORT_STATUSES)}")
        if not isinstance(stage, str) or not isinstance(error, str):
            raise bad_request("stage and error must be strings")

        saved = store.save_status_report(
            report_id=report_id,
            device_id=device.device_id,
            status=status,
            stage=stage[:50],
            error=error[:MAX_ERROR_LENGTH],
            **versions,
        )
        if not saved:
            log.info("%s: report %s already received; ignored", device.device_id, report_id)
            return jsonify(saved=False, duplicate=True), 200

        log.info(
            "%s: %s -> %s %s, now on %s%s",
            device.device_id,
            versions["from_version"],
            versions["to_version"],
            status,
            versions["installed_version"],
            f" ({stage}: {error})" if error else "",
        )
        return jsonify(saved=True), 201

    return app


class _LoopbackThreadedServer(ThreadedWSGIServer):
    """ThreadedWSGIServer without the reverse-DNS lookup on bind.

    HTTPServer.server_bind() resolves the bind address with socket.getfqdn(). On macOS 15+
    that reverse lookup of loopback addresses can hang for 30+ seconds at the OS resolver
    layer (actions/setup-python#1223), stalling startup so long that the persistence test's
    server process never gets ready. The name is only used for the WSGI SERVER_NAME
    variable, so the bind address itself is fine.
    """

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ota.server", description="Run the OTA server.")
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="port to listen on (default: 8000)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("OTA_DATA_DIR", "var")),
        help="folder for the database, artifacts and credentials (default: ./var or $OTA_DATA_DIR)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # our own request log replaces it
    app = create_app(args.data_dir)
    httpd = _LoopbackThreadedServer(args.host, args.port, app)
    log.info("data dir: %s", args.data_dir.resolve())
    log.info("listening on http://%s:%d", args.host, httpd.server_port)
    try:
        with contextlib.suppress(KeyboardInterrupt):
            httpd.serve_forever()
    finally:
        httpd.server_close()
