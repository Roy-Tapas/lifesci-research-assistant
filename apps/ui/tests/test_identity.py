"""Visitor cookies, the network hash, Turnstile verification and the UI settings."""

import uuid

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from ui.identity import (
    HUMAN_COOKIE,
    LINK_COOKIE,
    UNKNOWN_NETWORK,
    VISITOR_COOKIE,
    RateLimiter,
    VisitorIdentity,
    client_ip,
    network_hash,
    truncated_network,
)
from ui.settings import UiSettings, load_ui_settings
from ui.turnstile import (
    TEST_SECRET_FAIL,
    TEST_SECRET_PASS,
    TEST_SITE_KEY_PASS,
    CloudflareVerifier,
)

SECRET = "s" * 40
NOW = 1_800_000_000


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def prod_settings(**kw: object) -> UiSettings:
    base: dict[str, object] = {
        "local_mode": False,
        "assertion_key": SecretStr("a" * 40),
        "cookie_secret": SecretStr(SECRET),
        "turnstile_site_key": TEST_SITE_KEY_PASS,
        "turnstile_secret": SecretStr(TEST_SECRET_PASS),
    }
    return UiSettings(**(base | kw))  # type: ignore[arg-type]


def jar(*specs: object) -> dict[str, str]:
    return {s.name: s.value for s in specs}  # type: ignore[attr-defined]


# --- cookies ------------------------------------------------------------------------------


def test_visitor_cookie_round_trips_and_is_random_per_visitor() -> None:
    ident = VisitorIdentity(prod_settings(), Clock())
    vid1, spec1 = ident.new_visitor_cookie()
    vid2, _ = ident.new_visitor_cookie()
    assert vid1 != vid2
    assert ident.read_visitor_id(jar(spec1)) == vid1
    visitor = ident.visitor(jar(spec1), "10.1.2.3", None)
    assert visitor is not None and visitor.visitor_id == vid1
    assert visitor.link_id is None and not visitor.passed_human_check(NOW)


def test_tampered_forged_and_foreign_visitor_cookies_are_ignored() -> None:
    ident = VisitorIdentity(prod_settings(), Clock())
    _, spec = ident.new_visitor_cookie()
    body, tag = spec.value.split(".")
    assert ident.read_visitor_id({VISITOR_COOKIE: f"{body}.{tag[:-3]}AAA"}) is None
    assert ident.read_visitor_id({VISITOR_COOKIE: "a" * 32}) is None  # unsigned id
    assert ident.read_visitor_id({VISITOR_COOKIE: ""}) is None
    other = VisitorIdentity(prod_settings(cookie_secret=SecretStr("t" * 40)), Clock())
    assert other.read_visitor_id(jar(spec)) is None  # signed with another secret
    assert ident.visitor({}, "1.2.3.4", None) is None


def test_a_cookie_issued_in_the_future_is_refused() -> None:
    clock = Clock(NOW + 10_000)
    ident = VisitorIdentity(prod_settings(), clock)
    _, spec = ident.new_visitor_cookie()
    clock.now = NOW
    assert ident.read_visitor_id(jar(spec)) is None


def test_human_claim_lasts_24_hours_and_is_tied_to_its_visitor() -> None:
    clock = Clock()
    ident = VisitorIdentity(prod_settings(), clock)
    vid_a, a = ident.new_visitor_cookie()
    vid_b, b = ident.new_visitor_cookie()
    human_a = ident.human_cookie(vid_a)
    assert human_a.max_age == 24 * 3600
    seen = ident.visitor(jar(a, human_a), None, None)
    assert seen is not None and seen.human_until == NOW + 24 * 3600
    assert seen.passed_human_check(NOW)
    # replayed on another visitor: B's own cookie plus A's human claim
    stolen = ident.visitor(jar(b, human_a), None, None)
    assert stolen is not None and stolen.human_until is None
    assert vid_b != vid_a
    clock.now = NOW + 24 * 3600  # expired
    expired = ident.visitor(jar(a, human_a), None, None)
    assert expired is not None and expired.human_until is None


def test_link_cookie_is_tied_to_the_visitor_and_to_the_cookie_expiry() -> None:
    clock = Clock()
    ident = VisitorIdentity(prod_settings(), clock)
    vid_a, a = ident.new_visitor_cookie()
    _, b = ident.new_visitor_cookie()
    link = uuid.uuid4()
    cookie = ident.link_cookie(vid_a, link)
    assert ident.visitor(jar(a, cookie), None, None).link_id == link  # type: ignore[union-attr]
    assert ident.visitor(jar(b, cookie), None, None).link_id is None  # type: ignore[union-attr]
    clock.now = NOW + 14 * 86400 + 1
    # the visitor cookie is still valid (30 days); the link cookie has run out
    assert ident.visitor(jar(a, cookie), None, None).link_id is None  # type: ignore[union-attr]


def test_cookies_of_one_kind_do_not_work_as_another() -> None:
    ident = VisitorIdentity(prod_settings(), Clock())
    vid, visitor = ident.new_visitor_cookie()
    human = ident.human_cookie(vid)
    assert ident.read_visitor_id({VISITOR_COOKIE: human.value}) is None
    swapped = ident.visitor(
        {VISITOR_COOKIE: visitor.value, HUMAN_COOKIE: visitor.value}, None, None
    )
    assert swapped is not None and swapped.human_until is None
    swapped = ident.visitor(
        {VISITOR_COOKIE: visitor.value, LINK_COOKIE: human.value}, None, None
    )
    assert swapped is not None and swapped.link_id is None


def test_cookie_flags_http_only_same_site_lax_and_secure_outside_local_mode() -> None:
    prod = VisitorIdentity(prod_settings(), Clock())
    _, spec = prod.new_visitor_cookie()
    header = prod.cookie_header(spec)
    assert "HttpOnly" in header and "SameSite=Lax" in header and "Secure" in header
    assert "Path=/" in header and "Max-Age=2592000" in header
    local = VisitorIdentity(UiSettings(), Clock())
    header = local.cookie_header(local.new_visitor_cookie()[1])
    assert "HttpOnly" in header and "SameSite=Lax" in header and "Secure" not in header


# --- network hash -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("203.0.113.77", "203.0.113.0/24"),
        ("203.0.113.1", "203.0.113.0/24"),
        ("2001:db8:abcd:12:1:2:3:4", "2001:db8:abcd::/48"),
        ("::ffff:198.51.100.9", "198.51.100.0/24"),
        ("not an ip", UNKNOWN_NETWORK),
        ("", UNKNOWN_NETWORK),
        (None, UNKNOWN_NETWORK),
    ],
)
def test_addresses_are_truncated_before_hashing(ip: str | None, expected: str) -> None:
    assert truncated_network(ip) == expected


def test_network_hash_groups_a_network_changes_daily_and_hides_the_address() -> None:
    day1, day2 = NOW, NOW + 86400
    a = network_hash(SECRET, "203.0.113.5", day1)
    assert a == network_hash(SECRET, "203.0.113.200", day1)  # same /24
    assert a != network_hash(SECRET, "203.0.114.5", day1)  # another /24
    assert a != network_hash(SECRET, "203.0.113.5", day2)  # key rotates each UTC day
    assert a != network_hash("t" * 40, "203.0.113.5", day1)
    assert len(a) == 32 and "203" not in a.replace(
        "2031", ""
    )  # hex digest, not the address
    assert network_hash(SECRET, "garbage", day1) == network_hash(SECRET, None, day1)


def test_client_ip_uses_the_right_most_trusted_forwarded_entry() -> None:
    xff = "6.6.6.6, 203.0.113.9"  # the left entry is client-supplied
    assert client_ip("10.0.0.1", xff, 1) == "203.0.113.9"
    assert client_ip("10.0.0.1", "1.1.1.1, 2.2.2.2, 3.3.3.3", 2) == "2.2.2.2"
    assert client_ip("10.0.0.1", xff, 0) == "10.0.0.1"  # no trusted proxy: the socket
    assert client_ip("10.0.0.1", None, 1) == "10.0.0.1"
    assert client_ip("10.0.0.1", "1.1.1.1", 3) == "10.0.0.1"  # fewer hops than expected


def test_visitor_network_follows_the_forwarded_address_in_production() -> None:
    ident = VisitorIdentity(prod_settings(trusted_proxy_hops=1), Clock())
    _, spec = ident.new_visitor_cookie()
    a = ident.visitor(jar(spec), "10.0.0.1", "9.9.9.9, 203.0.113.5")
    b = ident.visitor(jar(spec), "10.0.0.2", "8.8.8.8, 203.0.113.77")
    c = ident.visitor(jar(spec), "10.0.0.1", "9.9.9.9, 198.51.100.5")
    assert a and b and c
    assert a.network_hash == b.network_hash != c.network_hash


# --- rate limiter -------------------------------------------------------------------------


def test_rate_limiter_is_a_sliding_window_per_key() -> None:
    t = Clock(0)
    limiter = RateLimiter(2, 10, t)
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b")
    t.now = 10.5
    assert limiter.allow("a")


# --- Turnstile ----------------------------------------------------------------------------


def verifier(handler: object, secret: str = TEST_SECRET_PASS) -> CloudflareVerifier:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return CloudflareVerifier(secret, http, "https://cf.invalid/siteverify")


@pytest.mark.asyncio
async def test_turnstile_pass_sends_secret_and_token_and_no_address() -> None:
    seen: list[httpx.Request] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True})

    assert (await verifier(ok).verify("tok-1")).passed is True
    body = seen[0].content.decode()
    assert "secret=" in body and "response=tok-1" in body and "remoteip" not in body


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            200, json={"success": False, "error-codes": ["invalid-input-response"]}
        ),
        httpx.Response(200, json={"success": "true"}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="not json"),
        httpx.Response(500, json={"success": True}),
        httpx.Response(403, json={"success": True}),
    ],
)
@pytest.mark.asyncio
async def test_turnstile_fails_closed_on_any_bad_answer(
    response: httpx.Response,
) -> None:
    assert (await verifier(lambda _r: response).verify("tok")).passed is False


@pytest.mark.asyncio
async def test_turnstile_fails_closed_on_network_errors_and_bad_tokens() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    assert (await verifier(boom).verify("tok")).passed is False
    calls: list[int] = []

    def count(_r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"success": True})

    assert (await verifier(count).verify("")).passed is False
    assert (await verifier(count).verify("x" * 5000)).passed is False
    assert calls == []  # never asked Cloudflare


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (
            httpx.Response(
                200, json={"success": False, "error-codes": ["invalid-input-secret"]}
            ),
            "invalid-input-secret",
        ),
        (
            httpx.Response(
                200, json={"success": False, "error-codes": ["Bad Code: <script>"]}
            ),
            "rejected",
        ),
        (httpx.Response(200, json={"success": False}), "rejected"),
        (httpx.Response(200, json=[1]), "bad-response"),
        (httpx.Response(200, text="not json"), "bad-response"),
        (httpx.Response(502, json={}), "bad-response"),
    ],
)
@pytest.mark.asyncio
async def test_turnstile_gives_a_safe_reason_code(
    response: httpx.Response, reason: str
) -> None:
    assert (await verifier(lambda _r: response).verify("tok")).reason == reason


@pytest.mark.asyncio
async def test_turnstile_reason_codes_for_our_own_refusals() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    assert (await verifier(boom).verify("tok")).reason == "unreachable"
    assert (await verifier(boom).verify("")).reason == "empty-token"
    assert (await verifier(boom).verify("x" * 5000)).reason == "token-too-long"
    ok = verifier(lambda _r: httpx.Response(200, json={"success": True}))
    assert (await ok.verify("tok")).reason == "ok"


@pytest.mark.asyncio
async def test_turnstile_does_not_compare_hostname_or_action() -> None:
    body = {"success": True, "hostname": "localhost", "action": "anything"}
    assert (
        await verifier(lambda _r: httpx.Response(200, json=body)).verify("t")
    ).passed


def test_cloudflare_published_test_keys_are_the_documented_ones() -> None:
    assert TEST_SITE_KEY_PASS.startswith("1x") and TEST_SECRET_PASS.startswith("1x")
    assert TEST_SECRET_FAIL.startswith("2x")


# --- settings -----------------------------------------------------------------------------


def test_local_mode_is_the_default_off_cloud_run_and_needs_no_keys() -> None:
    s = load_ui_settings({})
    assert s.local_mode and not s.require_human and not s.cookie_secure
    assert s.signing_key and s.cookie_key  # development defaults


def test_local_mode_is_refused_on_cloud_run() -> None:
    with pytest.raises(ValidationError, match="Cloud Run"):
        load_ui_settings({"K_SERVICE": "ui", "UI_LOCAL_MODE": "1"})
    with pytest.raises(
        ValidationError
    ):  # unset on Cloud Run means production: needs keys
        load_ui_settings({"K_SERVICE": "ui"})
    with pytest.raises(ValidationError, match="Cloud Run"):
        UiSettings(local_mode=True, on_cloud_run=True)


def test_production_needs_every_key_and_refuses_the_development_key() -> None:
    from core.visitor import DEV_ASSERTION_KEY

    env = {
        "UI_LOCAL_MODE": "0",
        "VISITOR_ASSERTION_KEY": "a" * 40,
        "UI_SECRET": SECRET,
        "TURNSTILE_SITE_KEY": TEST_SITE_KEY_PASS,
        "TURNSTILE_SECRET": TEST_SECRET_PASS,
    }
    s = load_ui_settings(env)
    assert s.require_human and s.cookie_secure and s.trusted_proxy_hops == 1
    for missing in (
        "VISITOR_ASSERTION_KEY",
        "UI_SECRET",
        "TURNSTILE_SITE_KEY",
        "TURNSTILE_SECRET",
    ):
        with pytest.raises(ValidationError):
            load_ui_settings({k: v for k, v in env.items() if k != missing})
    with pytest.raises(ValidationError):
        load_ui_settings(env | {"UI_SECRET": "short"})
    with pytest.raises(ValidationError, match="development"):
        load_ui_settings(env | {"VISITOR_ASSERTION_KEY": DEV_ASSERTION_KEY})
    assert "a" * 40 not in repr(s) and SECRET not in repr(s)  # secrets are masked
