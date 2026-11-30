"""The client's checks on an update offer, before anything is downloaded."""

import pytest

from ota.client.errors import VerificationError
from ota.client.updater import Updater
from ota.signing import load_private_key, load_public_key, sign_manifest

SHA = "a" * 64


@pytest.fixture
def updater(tmp_path, keys):
    return Updater(
        tmp_path / "device",
        server=None,
        public_key=load_public_key(keys.public),
        device_id="device-001",
        channel="stable",
        max_size=1000,
    )


@pytest.fixture
def offer(keys):
    """offer(version="0.9.0") builds a correctly signed offer with some fields changed."""

    def _offer(url=f"/v1/artifacts/{SHA}", **changes):
        manifest = {"channel": "stable", "sha256": SHA, "size": 10, "version": "1.1.0", **changes}
        signature = sign_manifest(manifest, load_private_key(keys.private))
        return {"update_available": True, "manifest": manifest, "signature": signature, "download_url": url}

    return _offer


def test_valid_offer_passes(updater, offer):
    assert updater.validate_offer(offer(), "1.0.0")["version"] == "1.1.0"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"version": "0.9.0"}, "downgrade protection"),
        ({"version": "1.0.0"}, "downgrade protection"),
        ({"version": "1.1"}, "version"),
        ({"channel": "beta"}, "channel 'beta'"),
        ({"size": 0}, "outside"),
        ({"size": 1001}, "outside"),
        ({"size": True}, "outside"),
        ({"size": "10"}, "outside"),
        ({"sha256": "xyz"}, "sha256"),
        ({"extra": "field"}, "unexpected fields"),
        ({"url": "http://evil.example/payload"}, "download_url"),
        ({"url": "//evil.example/payload"}, "download_url"),
    ],
)
def test_signed_but_unacceptable_offers_are_refused(updater, offer, changes, message):
    """Even with a valid signature the client still checks what it is being asked to install:
    a replayed old release (downgrade) is correctly signed, for example."""
    with pytest.raises(VerificationError, match=message):
        updater.validate_offer(offer(**changes), "1.0.0")


def test_manifest_changed_after_signing_is_refused(updater, offer):
    tampered = offer()
    tampered["manifest"]["sha256"] = "b" * 64
    with pytest.raises(VerificationError, match="signature is invalid"):
        updater.validate_offer(tampered, "1.0.0")


@pytest.mark.parametrize("signature", [None, "", 5])
def test_missing_signature_is_refused(updater, offer, signature):
    unsigned = {**offer(), "signature": signature}
    with pytest.raises(VerificationError, match="signature is invalid"):
        updater.validate_offer(unsigned, "1.0.0")


def test_missing_manifest_is_refused(updater):
    with pytest.raises(VerificationError, match="manifest is missing"):
        updater.validate_offer({"update_available": True, "manifest": "1.1.0"}, "1.0.0")
