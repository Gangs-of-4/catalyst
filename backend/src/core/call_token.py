"""Signed, short-lived call tokens for our own voice stack (ADR-0040, voice-stack.md §4, issue #85).

`POST /api/try/{public_id}/start` issues one for a business on the `own` stack, and the voice
service checks it with `verify()` before it accepts the call. **The business comes from the token,
never from the browser.**

Signed with `VOICE_TOKEN_SECRET` (HMAC-SHA256). That secret is separate from `SESSION_SECRET`, so
the voice service never holds the key that signs logins.

Format (contracts.md §6.3): `<payload>.<signature>`, both base64url without padding. The payload is
compact JSON: `{"v": 1, "tid", "public_id", "call_id", "exp", "max_s"}`. `exp` is Unix seconds.
"""

import base64
import binascii
import hashlib
import hmac
import json
import time
import uuid

from .config import env

SECRET_ENV = "VOICE_TOKEN_SECRET"
MIN_SECRET_LENGTH = 32
TTL_SECONDS = 60
VERSION = 1
_TEXT_CLAIMS = ("tid", "public_id", "call_id")


class BadToken(Exception):
    """The token is missing, forged, malformed, from another version or expired. The message names
    the reason only, never a claim."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _secret() -> bytes | None:
    value = env(SECRET_ENV)
    return value.encode() if len(value) >= MIN_SECRET_LENGTH else None


def configured() -> bool:
    """True when the secret is set and long enough to issue and check tokens."""
    return _secret() is not None


def _sign(key: bytes, payload: str) -> str:
    return _b64(hmac.new(key, payload.encode(), hashlib.sha256).digest())


def issue(
    tid: str, public_id: str, max_call_seconds: int, now: float | None = None
) -> tuple[str, str]:
    """A token for one new call, and that call's id. Raises RuntimeError if the secret isn't set,
    so check `configured()` first."""
    key = _secret()
    if key is None:
        raise RuntimeError(f"{SECRET_ENV} must be set, 32+ characters, for our own voice stack.")
    call_id = "own-" + uuid.uuid4().hex
    claims = {
        "v": VERSION,
        "tid": tid,
        "public_id": public_id,
        "call_id": call_id,
        "exp": int(time.time() if now is None else now) + TTL_SECONDS,
        "max_s": max_call_seconds,
    }
    payload = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    return f"{payload}.{_sign(key, payload)}", call_id


def verify(token: str | None, now: float | None = None) -> dict:
    """The token's claims if it is genuine and unexpired, else BadToken. The voice service must also
    accept each `call_id` only once: the expiry alone doesn't stop a replay inside the minute."""
    key = _secret()
    if key is None:
        raise BadToken("not configured")
    if not (token or "").isascii():  # base64url is ASCII; anything else can't be ours
        raise BadToken("malformed")
    payload, dot, sig = (token or "").partition(".")
    if not (payload and dot and sig):
        raise BadToken("malformed")
    if not hmac.compare_digest(sig, _sign(key, payload)):
        raise BadToken("bad signature")
    try:
        claims = json.loads(_unb64(payload))
    except (ValueError, binascii.Error):
        raise BadToken("malformed") from None
    if not isinstance(claims, dict) or claims.get("v") != VERSION:
        raise BadToken("unknown version")
    if not all(isinstance(claims.get(k), str) and claims[k] for k in _TEXT_CLAIMS):
        raise BadToken("malformed")
    exp, max_s = claims.get("exp"), claims.get("max_s")
    if not isinstance(exp, int) or not isinstance(max_s, int):
        raise BadToken("malformed")
    if exp <= int(time.time() if now is None else now):
        raise BadToken("expired")
    return claims
