"""The downloader against a deliberately misbehaving server."""

import threading

import pytest
from flask import Flask, Response
from werkzeug.serving import make_server

from ota.client.api import UpdateServer
from ota.client.errors import DownloadError, ProtocolError

BODY = b"0123456789" * 10  # 100 bytes


@pytest.fixture
def bad_server():
    app = Flask(__name__)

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

    @app.get("/v1/updates")
    def not_json():
        return Response("<html>hello</html>")

    httpd = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield UpdateServer(f"http://127.0.0.1:{httpd.server_port}", retries=2, backoff=0)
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


def test_non_json_update_response_is_a_protocol_error(bad_server):
    with pytest.raises(ProtocolError, match="not JSON"):
        bad_server.check("device-001", "1.0.0", "stable")
