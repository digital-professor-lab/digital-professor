"""Signed, opaque context tokens for Tavus Custom LLM requests."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import TypedDict


_MIN_SECRET_LENGTH = 32
_MAX_TOKEN_LENGTH = 2048
_MAX_TTL_SECONDS = 3600


class TavusContextError(ValueError):
    """Raised when a Tavus session context token is invalid or expired."""


class TavusContextClaims(TypedDict):
    version: int
    token_id: str
    expires_at: int


def issue_tavus_context(
    secret: str,
    *,
    ttl_seconds: int = _MAX_TTL_SECONDS,
    now: int | None = None,
) -> tuple[str, str, int]:
    """Create an opaque token bound to server-side session state."""
    _require_secret(secret)
    if not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
        raise TavusContextError("Tavus context lifetime is outside the allowed range.")

    issued_at = int(time.time()) if now is None else now
    expires_at = issued_at + ttl_seconds
    token_id = secrets.token_urlsafe(24)
    payload = json.dumps(
        {"version": 1, "token_id": token_id, "expires_at": expires_at},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded_payload = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signature = hmac.new(secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256)
    return f"{encoded_payload}.{signature.hexdigest()}", token_id, expires_at


def verify_tavus_context(
    token: str,
    secret: str,
    *,
    now: int | None = None,
) -> TavusContextClaims:
    """Verify a token signature and expiry without exposing its session binding."""
    _require_secret(secret)
    if not token or len(token) > _MAX_TOKEN_LENGTH:
        raise TavusContextError("Tavus context token is invalid.")

    try:
        encoded_payload, provided_signature = token.split(".", 1)
        if len(provided_signature) != 64:
            raise TavusContextError("Tavus context token is invalid.")
        expected_signature = hmac.new(
            secret.encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(provided_signature, expected_signature):
            raise TavusContextError("Tavus context token is invalid.")

        payload_bytes = base64.urlsafe_b64decode(
            encoded_payload + "=" * (-len(encoded_payload) % 4)
        )
        payload = json.loads(payload_bytes)
    except (UnicodeError, ValueError, json.JSONDecodeError) as error:
        if isinstance(error, TavusContextError):
            raise
        raise TavusContextError("Tavus context token is invalid.") from error

    if not isinstance(payload, dict):
        raise TavusContextError("Tavus context token is invalid.")
    token_id = payload.get("token_id")
    expires_at = payload.get("expires_at")
    current_time = int(time.time()) if now is None else now
    if (
        payload.get("version") != 1
        or not isinstance(token_id, str)
        or not token_id
        or type(expires_at) is not int
        or expires_at <= current_time
        or expires_at > current_time + _MAX_TTL_SECONDS
    ):
        raise TavusContextError("Tavus context token is invalid or expired.")

    return {
        "version": 1,
        "token_id": token_id,
        "expires_at": expires_at,
    }


def _require_secret(secret: str) -> None:
    if len(secret) < _MIN_SECRET_LENGTH:
        raise TavusContextError("DP_TAVUS_CONTEXT_SECRET must be at least 32 characters.")
