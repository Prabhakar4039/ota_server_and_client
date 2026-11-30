"""The downloader and update check against a deliberately misbehaving server."""

import threading

import pytest
from flask import Flask, Response, request
from werkzeug.serving import make_server

from ota.client.api import RETRY, SENT, UpdateServer
from ota.client.errors import AuthError, DownloadError, ProtocolError

BODY = b"0123456789" * 10  # 100 bytes
TOKEN = "test-token-0123456789"


@pytest.fixture
def bad_server():
    app = Flask(__name__)
    seen = {}

    @app.get("/endless")
    def endless():
        # A generator body: no Content-Length, so only the byte counter can stop it.
        return Response(b"x" * 1000 for _ in range(1000))

    @app.get("/ignores-range")
    def ignores_range():
        return Response(BODY)  # always 200 with the full body, even when a Range is asked for

    @app.get("/wrong-range")
    def wrong_range():
        return Response(BODY[50:], status=206, headers={"Content-Range": "bytes 50-99/100"})

    @app.get("/missing")
    def missing():
        return Response("gone", status=404)

    @app.get("/device/next")
    def next_update():
        seen["authorization"] = request.headers.get("Authorization")
        mode = request.args.get("device_id")
        if mode == "html":
            return Response("<html>hello</html>")
        if mode == "unauthorized":
            return Response("{}", status=401)
        if mode == "forbidden":
            return Response("{}", status=403)
        return Response(status=204)

    @app.post("/device/status")
    def status():
        return Response("{}", status=503 if request.json.get("status") == "busy" else 201)

    httpd = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    server = UpdateServer(f"http://127.0.0.1:{httpd.server_port}", TOKEN, retries=2, backoff=0)
    server.seen = seen
    yield server
    httpd.shutdown()


def test_stream_longer_than_the_signed_size_is_cut_off(bad_server, tmp_path):
    dest = tmp_path / "x.part"
    with pytest.raises(DownloadError, match="more data than the signed release size") as info:
        bad_server.download("/endless", dest, expected_size=5000)
    assert not info.value.resumable
    assert dest.stat().st_size <= 5000  # never wrote past the limit


def test_server_that_ignores_range_restarts_cleanly(bad_server, tmp_path):
    dest = tmp_path / "x.part"
    dest.write_bytes(BODY[:40])  # pretend an earlier attempt got 40 bytes
    bad_server.download("/ignores-range", dest, expected_size=len(BODY))
    assert dest.read_bytes() == BODY  # not 40 old bytes + 100 new ones


def test_wrong_content_range_is_refused(bad_server, tmp_path):
    dest = tmp_path / "x.part"
    dest.write_bytes(BODY[:40])
    with pytest.raises(DownloadError, match="wrong byte range"):
        bad_server.download("/wrong-range", dest, expected_size=len(BODY))


def test_http_404_is_not_retried(bad_server, tmp_path):
    with pytest.raises(DownloadError, match="HTTP 404") as info:
        bad_server.download("/missing", tmp_path / "x.part", expected_size=10)
    assert not info.value.resumable


def test_already_complete_partial_is_not_downloaded_again(bad_server, tmp_path):
    dest = tmp_path / "x.part"
    dest.write_bytes(BODY)
    bad_server.download("/missing", dest, expected_size=len(BODY))  # would 404 if requested


def test_update_check_sends_the_token_and_understands_204(bad_server):
    assert bad_server.next_update("device-001", "1.0.0") is None
    assert bad_server.seen["authorization"] == f"Bearer {TOKEN}"


def test_non_json_update_response_is_a_protocol_error(bad_server):
    with pytest.raises(ProtocolError, match="not JSON"):
        bad_server.next_update("html", "1.0.0")


@pytest.mark.parametrize(("mode", "message"), [("unauthorized", "HTTP 401"), ("forbidden", "HTTP 403")])
def test_credential_rejections_are_auth_errors(bad_server, mode, message):
    with pytest.raises(AuthError, match=message):
        bad_server.next_update(mode, "1.0.0")


def test_status_send_outcomes(bad_server):
    assert bad_server.send_status({"status": "success"}) == SENT
    assert bad_server.send_status({"status": "busy"}) == RETRY  # 503: try again later
