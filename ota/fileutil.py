"""File helpers shared by the server, the admin tool and the client."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path

CHUNK_SIZE = 64 * 1024


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file, read in chunks so large files do not fill memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def write_atomic(path: Path, data: bytes) -> None:
    """Write a file so readers see either the old content or the new content, never half.

    The data goes to a temporary file in the same folder, is flushed to disk, and is then
    moved over the target with os.replace(), which is atomic on Windows, macOS and Linux.
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_json_atomic(path: Path, value: object) -> None:
    write_atomic(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def write_secret(path: Path, data: bytes) -> None:
    """write_atomic, then make the file readable by its owner only (ignored on Windows)."""
    write_atomic(path, data)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
