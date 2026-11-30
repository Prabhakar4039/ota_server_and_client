import base64

import pytest

from ota.signing import (
    canonical_bytes,
    generate_keypair,
    load_private_key,
    load_public_key,
    sign_manifest,
    verify_manifest,
)

MANIFEST = {"channel": "stable", "sha256": "a" * 64, "size": 42, "version": "1.1.0"}


def test_signature_round_trip(keys):
    signature = sign_manifest(MANIFEST, load_private_key(keys.private))
    assert verify_manifest(MANIFEST, signature, load_public_key(keys.public))


@pytest.mark.parametrize(
    "change",
    [{"version": "9.9.9"}, {"sha256": "b" * 64}, {"size": 43}, {"channel": "beta"}, {"extra": 1}],
)
def test_any_change_to_the_manifest_breaks_the_signature(keys, change):
    signature = sign_manifest(MANIFEST, load_private_key(keys.private))
    assert not verify_manifest({**MANIFEST, **change}, signature, load_public_key(keys.public))


def test_signature_from_another_key_is_rejected(tmp_path, keys):
    generate_keypair(tmp_path / "other.key", tmp_path / "other.pub")
    forged = sign_manifest(MANIFEST, load_private_key(tmp_path / "other.key"))
    assert not verify_manifest(MANIFEST, forged, load_public_key(keys.public))


@pytest.mark.parametrize(
    "signature",
    ["", "not base64 !!", base64.b64encode(b"too short").decode(), base64.b64encode(bytes(64)).decode()],
)
def test_garbage_signatures_are_rejected_not_crashing(keys, signature):
    assert not verify_manifest(MANIFEST, signature, load_public_key(keys.public))


def test_canonical_bytes_do_not_depend_on_key_order():
    reordered = dict(reversed(list(MANIFEST.items())))
    assert canonical_bytes(reordered) == canonical_bytes(MANIFEST)


def test_loading_the_wrong_kind_of_key_fails(keys):
    with pytest.raises(ValueError):
        load_private_key(keys.public)
