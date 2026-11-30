"""The pre-activation health check of a staged candidate."""

import pytest

from ota.client import faults
from ota.client.errors import HealthCheckError
from ota.client.health import check_candidate
from tests.conftest import REPO_ROOT, big_content_for, content_for


def write(tmp_path, data):
    path = tmp_path / "candidate.part"
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def test_healthy_candidate_passes(tmp_path):
    check_candidate(write(tmp_path, content_for("1.1.0")), "1.1.0")
    check_candidate(write(tmp_path, big_content_for("1.1.0")), "1.1.0")


def test_comments_and_blank_lines_are_allowed(tmp_path):
    check_candidate(write(tmp_path, "# header\n\napp_name = x\n  \napp_version = 1.1.0\n"), "1.1.0")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("app_name = x\n", "missing app_version"),
        ("app_version = 1.1.0\n", "missing app_name"),
        ("app_name =\napp_version = 1.1.0\n", "missing app_name"),
        ("app_name = x\napp_version = 1.2.0\n", "says app_version 1.2.0 but the release is 1.1.0"),
        ("app_name = x\napp_version = 1.1.0\nthis is not config\n", "line 3"),
        ("app_name = x\napp_version = 1.1.0\nBad Key = 1\n", "line 3"),
        ("", "missing app_name, app_version"),
    ],
)
def test_broken_candidates_fail(tmp_path, text, message):
    with pytest.raises(HealthCheckError, match=message):
        check_candidate(write(tmp_path, text), "1.1.0")


def test_binary_candidate_fails(tmp_path):
    with pytest.raises(HealthCheckError, match="not UTF-8"):
        check_candidate(write(tmp_path, bytes(range(256)) * 4), "1.1.0")


def test_injected_fault_fails_the_check(tmp_path, monkeypatch):
    monkeypatch.setenv(faults.ENV_VAR, "health-check")
    with pytest.raises(HealthCheckError, match="injected fault"):
        check_candidate(write(tmp_path, content_for("1.1.0")), "1.1.0")


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0", "1.2.0"])
def test_sample_artifacts_are_healthy(version):
    check_candidate(REPO_ROOT / "samples" / f"app-{version}.txt", version)


def test_sample_broken_build_is_rejected():
    with pytest.raises(HealthCheckError, match="says app_version 1.2.0 but the release is 1.3.0"):
        check_candidate(REPO_ROOT / "samples" / "app-1.3.0-broken.txt", "1.3.0")
