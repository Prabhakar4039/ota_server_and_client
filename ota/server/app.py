"""HTTP API of the update server.

    GET  /healthz                    liveness check
    GET  /v1/updates                 "I run version X on channel Y; is there anything newer?"
    GET  /v1/artifacts/<sha256>      download an update file (supports HTTP Range for resume)
    POST /v1/reports                 device reports the result of an update attempt

Releases are managed with the admin CLI (python -m ota.admin), not over HTTP, so the server
exposes no write access to releases at all.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from flask import Flask, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from ota.server.selection import choose_release
from ota.server.store import REPORT_STATUSES, Store
from ota.validation import CHANNEL_RE, DEFAULT_CHANNEL, DEVICE_ID_RE, SHA256_RE, matches
from ota.versions import is_valid_version

log = logging.getLogger("ota.server")

MAX_ERROR_LENGTH = 1000


def _error(status: int, code: str, message: str):
    return jsonify(error=code, message=message), status


def create_app(data_dir: Path) -> Flask:
    # Absolute on purpose: Flask's send_file() resolves relative paths against the package
    # folder, not the working directory (see docs/DEBUG_LOG.md, entry 1).
    data_dir = Path(data_dir).resolve()
    store = Store(data_dir / "ota.db")
    blob_dir = data_dir / "blobs"

    app = Flask(__name__)
    app.config["OTA_STORE"] = store
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # request bodies are small JSON reports

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        code = (exc.name or "error").lower().replace(" ", "_")
        return _error(exc.code or 500, code, exc.description or "")

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    @app.get("/v1/updates")
    def check_for_update():
        device_id = request.args.get("device_id", "")
        current = request.args.get("current_version", "")
        channel = request.args.get("channel", DEFAULT_CHANNEL)

        if not matches(DEVICE_ID_RE, device_id):
            return _error(400, "bad_request", "device_id must be 1-64 of: letters digits . _ -")
        if not is_valid_version(current):
            return _error(400, "bad_request", "current_version must look like 1.0.0")
        if not matches(CHANNEL_RE, channel):
            return _error(400, "bad_request", "channel must be lowercase letters, digits or -")

        store.touch_device(device_id, channel, current)
        release = choose_release(store.list_releases(channel), device_id, channel, current)

        if release is None:
            log.info("check device=%s version=%s channel=%s: up to date", device_id, current, channel)
            return jsonify(update_available=False)

        log.info(
            "check device=%s version=%s channel=%s: offering %s",
            device_id,
            current,
            channel,
            release.version,
        )
        return jsonify(
            update_available=True,
            manifest=release.manifest,
            signature=release.signature,
            download_url=f"/v1/artifacts/{release.sha256}",
        )

    @app.get("/v1/artifacts/<sha256>")
    def download_artifact(sha256: str):
        # Validate the name before touching the filesystem: only 64 hex chars can reach a path.
        if not matches(SHA256_RE, sha256) or not store.is_artifact_available(sha256):
            return _error(404, "not_found", "no such artifact")
        path = blob_dir / sha256
        if not path.is_file():
            log.error("artifact %s is in the database but missing from %s", sha256, blob_dir)
            return _error(404, "not_found", "no such artifact")
        # conditional=True turns on HTTP Range support, which the client uses to resume.
        return send_file(
            path,
            mimetype="application/octet-stream",
            conditional=True,
            etag=sha256,
            download_name=f"{sha256}.bin",
        )

    @app.post("/v1/reports")
    def submit_report():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _error(400, "bad_request", "body must be a JSON object")

        device_id = body.get("device_id")
        from_version = body.get("from_version")
        to_version = body.get("to_version")
        status = body.get("status")
        stage = body.get("stage", "")
        error = body.get("error", "")

        if not matches(DEVICE_ID_RE, device_id):
            return _error(400, "bad_request", "device_id is missing or invalid")
        if not is_valid_version(from_version) or not is_valid_version(to_version):
            return _error(400, "bad_request", "from_version and to_version must look like 1.0.0")
        if status not in REPORT_STATUSES:
            return _error(400, "bad_request", f"status must be one of {', '.join(REPORT_STATUSES)}")
        if not isinstance(stage, str) or not isinstance(error, str):
            return _error(400, "bad_request", "stage and error must be strings")

        store.add_report(
            device_id=device_id,
            from_version=from_version,
            to_version=to_version,
            status=status,
            stage=stage[:50],
            error=error[:MAX_ERROR_LENGTH],
        )
        log.info(
            "report device=%s %s -> %s: %s%s",
            device_id,
            from_version,
            to_version,
            status,
            f" at {stage}: {error}" if error else "",
        )
        return jsonify(saved=True), 201

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ota.server", description="Run the OTA server.")
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="port to listen on (default: 8000)")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("OTA_DATA_DIR", "var")),
        help="folder for the database and artifacts (default: ./var or $OTA_DATA_DIR)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    app = create_app(args.data_dir)
    log.info("data dir: %s", args.data_dir.resolve())
    app.run(host=args.host, port=args.port, threaded=True)
