"""
Authentication primitives: password hashing (PBKDF2-HMAC-SHA256, stdlib) and
JWT encode/decode (pyjwt, already a runtime dep).

Keeping this small and dependency-minimal so the smallest correct diff lands
without introducing bcrypt/passlib.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from app.config import settings

_PBKDF2_ITERATIONS = 240_000
_SALT_BYTES = 16
_HASH_ALGO = "sha256"


def hash_password(password: str) -> str:
    """Return a storable hash string `pbkdf2_sha256$iter$salt_hex$hash_hex`."""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        _HASH_ALGO, password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check against a hash produced by `hash_password`."""
    try:
        scheme, iter_s, salt_hex, hash_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    try:
        iterations = int(iter_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac(
        _HASH_ALGO, password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(digest, expected)


def create_access_token(
    *,
    user_id: str,
    tenant_id: str,
    username: str,
    role: str,
) -> str:
    """Encode a short-lived HS256 JWT with the claims consumed by deps.py."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "tenant_id": tenant_id,
        "username": username,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(
            (now + timedelta(minutes=settings.access_token_expire_minutes)).timestamp()
        ),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


class InvalidTokenError(Exception):
    pass


def decode_access_token(token: str) -> dict[str, Any]:
    """Return the decoded claims or raise InvalidTokenError."""
    try:
        return jwt.decode(
            token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc
