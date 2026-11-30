"""Ed25519 signing of release manifests.

The admin tool signs each manifest with a private key that never leaves the publisher's
machine. Devices hold only the public key. A hash alone proves a download is intact, but the
hash comes from the same server as the file; the signature proves the release really came
from the publisher, so a tampered server or artifact store cannot push its own update.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

# Exactly these fields are signed. Anything else in a server response is not trusted.
MANIFEST_FIELDS = ("hardware_model", "sha256", "size", "tenant", "version")

SIGNATURE_LENGTH = 64  # bytes, for Ed25519


def canonical_bytes(manifest: dict) -> bytes:
    """One fixed byte encoding of a manifest, so signer and verifier hash identical bytes."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")


def generate_keypair(private_path: Path, public_path: Path) -> None:
    key = Ed25519PrivateKey.generate()
    private_path = Path(private_path)
    public_path = Path(public_path)
    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)

    private_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    with contextlib.suppress(OSError):
        os.chmod(private_path, 0o600)  # owner-only on macOS/Linux; ignored on Windows

    public_path.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )


def load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(f"{path} is not an Ed25519 private key")
    return key


def load_public_key(path: Path) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(Path(path).read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError(f"{path} is not an Ed25519 public key")
    return key


def sign_manifest(manifest: dict, private_key: Ed25519PrivateKey) -> str:
    return base64.b64encode(private_key.sign(canonical_bytes(manifest))).decode("ascii")


def is_signature_format(signature: object) -> bool:
    """Base64 of exactly 64 bytes. Says nothing about whether the signature is valid."""
    if not isinstance(signature, str):
        return False
    try:
        return len(base64.b64decode(signature, validate=True)) == SIGNATURE_LENGTH
    except (binascii.Error, ValueError):
        return False


def verify_manifest(manifest: dict, signature: str, public_key: Ed25519PublicKey) -> bool:
    try:
        raw = base64.b64decode(signature, validate=True)
        public_key.verify(raw, canonical_bytes(manifest))
    except (InvalidSignature, binascii.Error, ValueError, TypeError):
        return False
    return True
