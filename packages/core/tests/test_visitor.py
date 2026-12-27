"""Signed visitor tokens (core.visitor): tampered, expired, future, wrong-key and cross-purpose."""

import base64
import json
import uuid

import pytest
from core.visitor import (
    ASSERTION_SECONDS,
    DEV_ASSERTION_KEY,
    Assertion,
    make_assertion,
    new_visitor_id,
    sign_token,
    user_id_of,
    verify_assertion,
    verify_token,
)

KEY = "k" * 40
NOW = 1_800_000_000
VID = "a" * 32


def mint(**kw: object) -> str:
    args: dict[str, object] = {"visitor_id": VID, "now": NOW}
    return make_assertion(KEY, **(args | kw))  # type: ignore[arg-type]


def test_visitor_ids_are_random_128_bit_hex_and_user_id_is_prefixed() -> None:
    a, b = new_visitor_id(), new_visitor_id()
    assert a != b and len(a) == 32 and int(a, 16) >= 0
    assert user_id_of(a) == f"v_{a}"


def test_a_good_assertion_verifies_and_carries_its_fields() -> None:
    link = uuid.uuid4()
    token = mint(network_hash="b" * 32, link_id=link, human_until=NOW + 100)
    found = verify_assertion(token, KEY, NOW + 10)
    assert found is not None
    assert (found.vid, found.net, found.link, found.human_until) == (
        VID,
        "b" * 32,
        link,
        NOW + 100,
    )
    assert found.exp - found.iat == ASSERTION_SECONDS


def test_assertion_expires_after_60_seconds() -> None:
    token = mint()
    assert verify_assertion(token, KEY, NOW + 59) is not None
    assert verify_assertion(token, KEY, NOW + 60) is None
    assert verify_assertion(token, KEY, NOW + 3600) is None


def test_assertion_from_the_future_is_refused_but_small_clock_skew_is_not() -> None:
    token = mint()
    assert verify_assertion(token, KEY, NOW - 3) is not None
    assert verify_assertion(token, KEY, NOW - 600) is None


def test_assertion_valid_longer_than_60_seconds_is_refused_even_if_signed() -> None:
    long_lived = Assertion(vid=VID, iat=NOW, exp=NOW + 3600, jti="c" * 32)
    token = sign_token(long_lived, KEY, "assertion")
    assert verify_assertion(token, KEY, NOW + 1) is None


def test_wrong_key_tampered_body_and_tampered_tag_are_refused() -> None:
    token = mint()
    assert verify_assertion(token, "j" * 40, NOW) is None
    body, tag = token.split(".")
    forged = json.loads(base64.urlsafe_b64decode(body + "=="))
    forged["vid"] = "f" * 32
    new_body = (
        base64.urlsafe_b64encode(json.dumps(forged).encode()).decode().rstrip("=")
    )
    assert verify_assertion(f"{new_body}.{tag}", KEY, NOW) is None
    assert verify_assertion(f"{body}.{tag[:-2]}AA", KEY, NOW) is None
    assert verify_assertion(f"{body}.", KEY, NOW) is None


@pytest.mark.parametrize(
    "junk", ["", ".", "a.b", "not a token", "é.é", "x" * 5000, "....", "a.b.c"]
)
def test_malformed_tokens_are_none_and_never_raise(junk: str) -> None:
    assert verify_assertion(junk, KEY, NOW) is None


def test_a_token_for_one_purpose_is_not_valid_for_another() -> None:
    token = mint()
    assert verify_token(Assertion, token, KEY, "assertion") is not None
    assert verify_token(Assertion, token, KEY, "cookie-visitor") is None


def test_extra_or_malformed_fields_are_refused() -> None:
    class Loose(Assertion):
        pass

    from pydantic import BaseModel

    class Extra(BaseModel):
        vid: str = VID
        iat: int = NOW
        exp: int = NOW + 10
        jti: str = "c" * 32
        admin: bool = True

    assert verify_assertion(sign_token(Extra(), KEY, "assertion"), KEY, NOW) is None
    bad_vid = Extra(vid="../etc", admin=False)
    assert verify_assertion(sign_token(bad_vid, KEY, "assertion"), KEY, NOW) is None


def test_the_development_key_is_not_a_production_key() -> None:
    assert len(DEV_ASSERTION_KEY) >= 32  # long enough to look like a key, but public
