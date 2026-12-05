"""Passwords, opaque tokens and signed module UI tokens."""

import base64
import hashlib
import hmac
import json
import secrets
import time

import argon2
from argon2 import exceptions as argon2_exceptions

UI_TOKEN_PREFIX = "ui."
# Pairing codes are typed by people: no 0/O, 1/I/L to confuse.
PAIRING_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIRING_CODE_LENGTH = 8

_hasher = argon2.PasswordHasher()
# Verified against when the email is unknown, so that a failed sign-in takes
# as long whether or not the account exists.
_DUMMY_HASH = _hasher.hash("bloom-dummy-password")


def hash_password(password: str) -> str:
    """Hashes a password with argon2id."""
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Checks a password against its hash, in constant time.

    Args:
        password_hash: The stored hash, or None if there is no such user.
        password: The password to check.

    Returns:
        Whether the password matches.
    """
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (
        argon2_exceptions.VerificationError,
        argon2_exceptions.InvalidHashError,
    ):
        return False
    return password_hash is not None


def new_token() -> str:
    """Returns a new random, URL-safe token with 256 bits of entropy."""
    return secrets.token_urlsafe(32)


def new_pairing_code() -> str:
    """Returns a new random pairing code, short enough to type."""
    return "".join(
        secrets.choice(PAIRING_CODE_ALPHABET)
        for _ in range(PAIRING_CODE_LENGTH)
    )


def normalize_pairing_code(code: str) -> str:
    """Returns a typed pairing code as issued: no dashes or spaces, upper case.

    Args:
        code: The code as typed, e.g. "abcd-efgh".

    Returns:
        The code to look up, e.g. "ABCDEFGH".
    """
    return "".join(code.split()).replace("-", "").upper()


def hash_token(token: str) -> str:
    """Returns the hex SHA-256 of a token, which is what gets stored."""
    return hashlib.sha256(token.encode()).hexdigest()


def _sign(secret_key: str, payload: bytes) -> str:
    digest = hmac.new(secret_key.encode(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def sign_ui_token(
    secret_key: str, module_id: str, session_id: str, ttl_seconds: int
) -> tuple[str, int]:
    """Mints a token that lets one user call one module's API.

    Args:
        secret_key: Core's secret key.
        module_id: The only module the token is valid for.
        session_id: The user session the token acts in; it stops working
            when that session ends.
        ttl_seconds: How long the token is valid.

    Returns:
        The token and its expiry as a Unix timestamp.
    """
    expires = int(time.time()) + ttl_seconds
    payload = json.dumps(
        {"m": module_id, "s": session_id, "e": expires}, separators=(",", ":")
    ).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    token = f"{UI_TOKEN_PREFIX}{encoded}.{_sign(secret_key, payload)}"
    return token, expires


def verify_ui_token(secret_key: str, token: str, module_id: str) -> str | None:
    """Checks a module UI token.

    Args:
        secret_key: Core's secret key.
        token: The token presented by the caller.
        module_id: The module being called.

    Returns:
        The id of the session the token acts in, or None if the token is
        invalid, expired or minted for another module.
    """
    try:
        encoded, signature = token.removeprefix(UI_TOKEN_PREFIX).split(".")
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        if not hmac.compare_digest(signature, _sign(secret_key, payload)):
            return None
        claims = json.loads(payload)
    except ValueError:
        return None
    if claims.get("m") != module_id or claims.get("e", 0) < time.time():
        return None
    return claims.get("s")
