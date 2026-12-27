"""Signed tokens shared by the UI and the API (ADR 0019).

A token is ``base64url(json).base64url(hmac)``. The HMAC key is derived from the secret and a
purpose string, so a token made for one purpose (a cookie) is never valid for another (the 60-second
assertion the UI sends to the API). Verification returns None for anything wrong and never says why,
and nothing here logs.
"""

import base64
import hashlib
import hmac
import json
import re
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# A public, non-secret key for local development. The API refuses it unless the local test
# identity is on, and neither service starts with it on Cloud Run.
DEV_ASSERTION_KEY = "local-development-only-key-not-a-secret-0000"
MIN_KEY_CHARS = 32
ASSERTION_SECONDS = 60
CLOCK_SKEW_SECONDS = 5
VISITOR_ID = re.compile(r"^[0-9a-f]{32}$")
NETWORK_HASH = re.compile(r"^[0-9a-f]{32}$")
JTI = re.compile(r"^[0-9a-f]{32}$")


def new_visitor_id() -> str:
    """A random 128-bit id, as 32 hex characters."""
    return uuid.uuid4().hex


def user_id_of(visitor_id: str) -> str:
    return f"v_{visitor_id}"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def derive_key(secret: str, purpose: str) -> bytes:
    return hmac.new(
        secret.encode("utf-8"), f"lifesci:{purpose}".encode(), hashlib.sha256
    ).digest()


def sign_token(payload: BaseModel, secret: str, purpose: str) -> str:
    body = _b64e(payload.model_dump_json(exclude_none=True).encode("utf-8"))
    mac = hmac.new(derive_key(secret, purpose), body.encode("ascii"), hashlib.sha256)
    return f"{body}.{_b64e(mac.digest())}"


def verify_token[T: BaseModel](
    model: type[T], token: str, secret: str, purpose: str
) -> T | None:
    """The payload if the signature and the shape are right, else None. Expiry is the caller's."""
    try:
        body, _, tag = token.partition(".")
        if not body or not tag or len(token) > 2048:
            return None
        expected = hmac.new(
            derive_key(secret, purpose), body.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64d(tag)):
            return None
        data: Any = json.loads(_b64d(body))
        return model.model_validate(data)
    except (ValueError, UnicodeError, ValidationError):
        return None


class Assertion(BaseModel):
    """What the UI tells the API about the caller, signed, valid for 60 seconds."""

    model_config = ConfigDict(extra="forbid")

    vid: str = Field(pattern=VISITOR_ID.pattern)
    net: str | None = Field(default=None, pattern=NETWORK_HASH.pattern)
    link: uuid.UUID | None = None
    human_until: int | None = None  # epoch seconds, from a passed Turnstile check
    iat: int
    exp: int
    jti: str = Field(pattern=JTI.pattern)


def make_assertion(
    secret: str,
    *,
    visitor_id: str,
    now: int,
    network_hash: str | None = None,
    link_id: uuid.UUID | None = None,
    human_until: int | None = None,
) -> str:
    return sign_token(
        Assertion(
            vid=visitor_id,
            net=network_hash,
            link=link_id,
            human_until=human_until,
            iat=now,
            exp=now + ASSERTION_SECONDS,
            jti=uuid.uuid4().hex,
        ),
        secret,
        "assertion",
    )


def verify_assertion(token: str, secret: str, now: int) -> Assertion | None:
    """The assertion if it is signed, current and no longer-lived than 60 seconds."""
    found = verify_token(Assertion, token, secret, "assertion")
    if found is None:
        return None
    if found.exp <= now or found.iat > now + CLOCK_SKEW_SECONDS:
        return None
    if found.exp - found.iat > ASSERTION_SECONDS:
        return None
    return found
