"""Bearer tokens for devices and the admin.

Tokens are 256-bit random strings. The server stores only their SHA-256, so a copy of the
database does not reveal any working credential. (A fast hash is fine here because the tokens
are random, not human-chosen passwords that could be guessed.)
"""

from __future__ import annotations

import hashlib
import secrets

from flask import Request


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def bearer_token(request: Request) -> str | None:
    """The token from 'Authorization: Bearer <token>', or None."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token
