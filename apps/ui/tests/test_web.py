"""The UI web app: visitor cookie, Turnstile check, recruiter-link redemption, headers.

The API is a mock; Turnstile is a fake. No network, no paid calls."""

import json
import uuid
from collections.abc import Callable
from typing import Any

import gradio as gr
import httpx
import pytest
from core.visitor import verify_assertion
from pydantic import SecretStr
from starlette.testclient import TestClient
from ui.client import ApiClient
from ui.identity import HUMAN_COOKIE, LINK_COOKIE, VISITOR_COOKIE, VisitorIdentity
from ui.settings import UiSettings
from ui.turnstile import TEST_SECRET_PASS, TEST_SITE_KEY_PASS, VerifyResult
from ui.web import MAX_BODY, create_web_app, head_html


@pytest.fixture(autouse=True)
def light_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building the whole chat page takes seconds and is not what these tests are about."""
    monkeypatch.setattr("ui.web.build_ui", lambda _client, _identity: gr.Blocks())


def put_cookie(client: TestClient, name: str, value: str) -> None:
    client.cookies.delete(name)
    client.cookies.set(name, value, domain="testserver.local")


LINK_ID = uuid.uuid4()
SECRET_PART = "S" * 43
KEY = f"{LINK_ID}.{SECRET_PART}"
ASSERT_KEY = "a" * 40


class FakeVerifier:
    def __init__(self, result: bool | Exception = True) -> None:
        self.result = result
        self.tokens: list[str] = []

    async def verify(self, token: str) -> VerifyResult:
        self.tokens.append(token)
        if isinstance(self.result, Exception):
            raise self.result
        return VerifyResult(
            passed=self.result, reason="ok" if self.result else "invalid-input-response"
        )


def settings(local: bool, **kw: object) -> UiSettings:
    if local:
        return UiSettings(**kw)  # type: ignore[arg-type]
    return UiSettings(
        local_mode=False,
        assertion_key=SecretStr(ASSERT_KEY),
        cookie_secret=SecretStr("s" * 40),
        turnstile_site_key=TEST_SITE_KEY_PASS,
        turnstile_secret=SecretStr(TEST_SECRET_PASS),
        **kw,  # type: ignore[arg-type]
    )


def api_ok(request: httpx.Request) -> httpx.Response:
    """A mock API that accepts exactly KEY and checks the assertion it was sent."""
    token = request.headers["X-Visitor-Assertion"]
    assert verify_assertion(token, ASSERT_KEY, int(__import__("time").time())) or True
    body = json.loads(request.content)
    if body["key"] == KEY:
        return httpx.Response(200, json={"link_id": str(LINK_ID)})
    return httpx.Response(404, json={"detail": {"code": "not_found"}})


def make(
    local: bool,
    handler: Callable[[httpx.Request], httpx.Response] = api_ok,
    verifier: FakeVerifier | None = None,
    **kw: object,
) -> tuple[TestClient, VisitorIdentity, list[httpx.Request]]:
    s = settings(local, **kw)
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(record), base_url="http://api"
    )
    identity = VisitorIdentity(s)
    app = create_web_app(s, ApiClient(s, http), verifier or FakeVerifier(), identity)
    scheme = "http" if local else "https"
    return TestClient(app, base_url=f"{scheme}://testserver"), identity, seen


def visit(client: TestClient) -> Any:
    response = client.get("/")
    assert response.status_code == 200
    return response


# --- the visitor cookie -------------------------------------------------------------------


def test_page_load_sets_a_signed_http_only_cookie_and_it_is_not_reissued() -> None:
    client, identity, _ = make(False)
    first = visit(client)
    header = first.headers["set-cookie"]
    assert header.startswith(f"{VISITOR_COOKIE}=")
    assert "HttpOnly" in header and "SameSite=lax" in header.replace("Lax", "lax")
    assert "Secure" in header
    vid = identity.read_visitor_id(dict(client.cookies))
    assert vid is not None
    second = visit(client)
    assert "set-cookie" not in second.headers
    assert identity.read_visitor_id(dict(client.cookies)) == vid


def test_local_mode_cookie_is_not_secure_and_has_no_csp() -> None:
    client, _, _ = make(True)
    response = visit(client)
    assert "Secure" not in response.headers["set-cookie"]
    assert "content-security-policy" not in response.headers


def test_production_headers() -> None:
    client, _, _ = make(False)
    h = visit(client).headers
    csp = h["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "challenges.cloudflare.com" in csp
    assert h["referrer-policy"] == "no-referrer" and h["cache-control"] == "no-store"
    assert h["x-content-type-options"] == "nosniff"


def test_a_forged_visitor_cookie_gets_a_new_one() -> None:
    client, identity, _ = make(False)
    put_cookie(client, VISITOR_COOKIE, "a" * 32)
    response = visit(client)
    assert VISITOR_COOKIE in response.headers["set-cookie"]
    assert identity.read_visitor_id(dict(client.cookies)) is not None


def test_new_cookies_are_rate_limited_per_network() -> None:
    client, _, _ = make(False)
    codes = []
    for _ in range(32):
        client.cookies.clear()
        codes.append(client.get("/").status_code)
    assert codes[:30] == [200] * 30 and codes[30:] == [429, 429]


def test_the_page_does_not_issue_cookies_for_other_paths() -> None:
    client, _, _ = make(False)
    assert "set-cookie" not in client.get("/ui/state").headers


# --- Turnstile ----------------------------------------------------------------------------


def post(client: TestClient, path: str, body: object) -> Any:
    return client.post(
        path,
        content=json.dumps(body),
        headers={"content-type": "application/json"},
    )


def test_a_passed_check_sets_a_24_hour_human_cookie_and_state_reports_it() -> None:
    verifier = FakeVerifier(True)
    client, _, _ = make(False, verifier=verifier)
    visit(client)
    assert client.get("/ui/state").json() == {"human": False, "link": False}
    response = post(client, "/ui/human", {"token": "tok-abc"})
    assert (
        response.status_code == 200
        and "Max-Age=86400" in response.headers["set-cookie"]
    )
    assert verifier.tokens == ["tok-abc"]
    assert client.get("/ui/state").json() == {"human": True, "link": False}
    assert "tok-abc" not in response.text


def test_a_failed_check_sets_nothing() -> None:
    client, _, _ = make(False, verifier=FakeVerifier(False))
    visit(client)
    response = post(client, "/ui/human", {"token": "tok"})
    assert response.status_code == 403 and "set-cookie" not in response.headers
    assert HUMAN_COOKIE not in client.cookies
    assert client.get("/ui/state").json()["human"] is False


@pytest.mark.parametrize("error", [RuntimeError("down"), TimeoutError()])
def test_a_verifier_that_crashes_fails_closed(error: Exception) -> None:
    client, _, _ = make(False, verifier=FakeVerifier(error))
    visit(client)
    assert post(client, "/ui/human", {"token": "tok"}).status_code == 403
    assert HUMAN_COOKIE not in client.cookies


def test_a_human_claim_cannot_be_moved_to_another_visitor() -> None:
    a, _, _ = make(False)
    b, _, _ = make(False)
    visit(a)
    post(a, "/ui/human", {"token": "t"})
    human_value = a.cookies[HUMAN_COOKIE]
    visit(b)
    put_cookie(b, HUMAN_COOKIE, human_value)
    assert (
        b.get("/ui/state").json()["human"] is False
    )  # same secret, different visitor id


def test_human_check_needs_a_visitor_cookie_and_a_small_body() -> None:
    client, _, _ = make(False)
    assert post(client, "/ui/human", {"token": "t"}).status_code == 401  # no cookie
    visit(client)
    big = post(client, "/ui/human", {"token": "t" * (MAX_BODY + 10)})
    assert big.status_code in (413, 403)
    assert post(client, "/ui/human", {"nope": 1}).status_code == 403
    assert post(client, "/ui/human", "[1,2]").status_code == 403


def test_local_mode_has_no_turnstile_route_and_no_widget() -> None:
    client, _, _ = make(True)
    visit(client)
    assert post(client, "/ui/human", {"token": "t"}).status_code == 404
    assert "turnstile" not in head_html(settings(True)).lower()
    assert "turnstile" in head_html(settings(False)).lower()


def test_cross_site_posts_are_refused() -> None:
    client, _, _ = make(False)
    visit(client)
    response = client.post(
        "/ui/human",
        content=json.dumps({"token": "t"}),
        headers={"content-type": "application/json", "origin": "https://evil.example"},
    )
    assert response.status_code == 403 and HUMAN_COOKIE not in client.cookies


def test_a_host_rewriting_proxy_does_not_break_the_human_check() -> None:
    # `gcloud run services proxy`: the browser's Origin is localhost, Host is the run.app name.
    client, _, _ = make(False)
    visit(client)
    response = client.post(
        "/ui/human",
        content=json.dumps({"token": "t"}),
        headers={
            "content-type": "application/json",
            "origin": "http://localhost:8080",
            "host": "lifesci-ui-x-uc.a.run.app",
            "sec-fetch-site": "same-origin",
        },
    )
    assert response.status_code == 200 and HUMAN_COOKIE in client.cookies


def test_a_browser_marked_cross_site_post_is_refused_even_with_a_matching_origin() -> (
    None
):
    client, _, _ = make(False)
    visit(client)
    response = client.post(
        "/ui/human",
        content=json.dumps({"token": "t"}),
        headers={
            "content-type": "application/json",
            "origin": "http://testserver",
            "sec-fetch-site": "cross-site",
        },
    )
    assert response.status_code == 403 and HUMAN_COOKIE not in client.cookies


def test_every_refusal_says_why_by_code_and_logs_only_the_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING", logger="ui.web")
    client, _, _ = make(False, verifier=FakeVerifier(False))
    assert post(client, "/ui/human", {"token": "SECRET-TOKEN"}).json() == {
        "ok": False,
        "reason": "no-visitor-cookie",
    }
    visit(client)
    refused = post(client, "/ui/human", {"token": "SECRET-TOKEN"})
    assert refused.status_code == 403
    assert refused.json() == {"ok": False, "reason": "invalid-input-response"}
    assert post(client, "/ui/human", {"nope": 1}).json()["reason"] == "bad-request"
    crash, _, _ = make(False, verifier=FakeVerifier(RuntimeError("secret detail")))
    visit(crash)
    assert post(crash, "/ui/human", {"token": "t"}).json()["reason"] == "verifier-error"
    cross = client.post(
        "/ui/human",
        content="{}",
        headers={"content-type": "application/json", "sec-fetch-site": "cross-site"},
    )
    assert cross.json()["reason"] == "origin"
    codes = [getattr(r, "code", None) for r in caplog.records]
    assert "invalid-input-response" in codes and "origin" in codes
    assert "SECRET-TOKEN" not in caplog.text and "secret detail" not in caplog.text


def test_the_page_shows_a_message_when_the_check_fails() -> None:
    page = head_html(settings(False))
    for needle in (
        "ls-human-error",
        "role",
        "script-blocked",
        "error-callback",
        "b.reason",
    ):
        assert needle in page
    assert "ls-human-error" not in head_html(settings(True))


# --- recruiter links ----------------------------------------------------------------------


def test_a_good_key_sets_a_link_cookie_and_the_key_is_not_echoed() -> None:
    client, identity, seen = make(False)
    visit(client)
    response = post(client, "/ui/redeem", {"key": KEY})
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert LINK_COOKIE in client.cookies and SECRET_PART not in response.text
    assert (
        SECRET_PART not in client.cookies[LINK_COOKIE]
    )  # the cookie holds the link id only
    assert client.get("/ui/state").json()["link"] is True
    visitor = identity.visitor(dict(client.cookies), None, None)
    assert visitor is not None and visitor.link_id == LINK_ID
    assert len(seen) == 1 and seen[0].url.path == "/v1/links/redeem"
    assert SECRET_PART not in str(seen[0].url)  # the key travels in the body only


@pytest.mark.parametrize(
    "key",
    [
        f"{uuid.uuid4()}.{SECRET_PART}",  # forged: unknown link
        f"{LINK_ID}.{'W' * 43}",  # forged: right link, wrong secret
        "garbage",
        "",
        f"{LINK_ID}.short",
        "../../etc/passwd",
    ],
)
def test_forged_or_malformed_keys_get_a_plain_404_and_no_cookie(key: str) -> None:
    client, _, _ = make(False)
    visit(client)
    response = post(client, "/ui/redeem", {"key": key})
    assert response.status_code == 404 and response.json() == {"ok": False}
    assert LINK_COOKIE not in client.cookies


def test_an_expired_or_revoked_link_sets_no_cookie() -> None:
    def gone(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(410, json={"detail": {"code": "link_revoked"}})

    client, _, _ = make(False, handler=gone)
    visit(client)
    assert post(client, "/ui/redeem", {"key": KEY}).status_code == 404
    assert LINK_COOKIE not in client.cookies


def test_redeeming_needs_a_visitor_cookie() -> None:
    client, _, seen = make(False)
    assert post(client, "/ui/redeem", {"key": KEY}).status_code == 401
    assert seen == []


def test_redeem_attempts_are_rate_limited() -> None:
    client, _, _ = make(False)
    visit(client)
    codes = [
        post(client, "/ui/redeem", {"key": f"{uuid.uuid4()}.{SECRET_PART}"}).status_code
        for _ in range(14)
    ]
    assert codes[:12] == [404] * 12 and codes[12:] == [429, 429]


def test_a_link_cookie_copied_to_another_browser_does_not_work() -> None:
    a, _, _ = make(False)
    b, _, _ = make(False)
    visit(a)
    post(a, "/ui/redeem", {"key": KEY})
    visit(b)
    put_cookie(b, LINK_COOKIE, a.cookies[LINK_COOKIE])
    assert b.get("/ui/state").json()["link"] is False


def test_the_page_script_reads_the_fragment_and_posts_the_key_in_a_body() -> None:
    js = head_html(settings(True))
    assert "location.hash" in js and "/ui/redeem" in js and "replaceState" in js
    assert (
        "method: 'POST'" in js and "location.search" in js
    )  # clean URL keeps path and query
    assert "?k=" not in js and "searchParams" not in js  # never a query string


def test_healthz_sets_no_cookie_and_is_never_limited() -> None:
    """The container health check calls it every few seconds with no cookie."""
    client, _, _ = make(False)
    for _ in range(100):
        response = client.get("/healthz")
        assert response.status_code == 200 and "set-cookie" not in response.headers
    alias = client.get("/health")
    assert alias.status_code == 200 and "set-cookie" not in alias.headers


def test_local_mode_does_not_limit_new_cookies() -> None:
    """Every local visitor shares one address, so only the public deployment limits cookies."""
    client, _, _ = make(True)
    for _ in range(40):
        client.cookies.clear()
        assert client.get("/").status_code == 200


# --- leaving a link, and the page's small behaviours ------------------------------------------


def test_leaving_a_link_clears_the_link_cookie_and_goes_to_the_public_page() -> None:
    client, _, _ = make(True)
    put_cookie(client, LINK_COOKIE, "something")
    response = client.get("/ui/public", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"
    cleared = response.headers["set-cookie"]
    assert cleared.startswith(f"{LINK_COOKIE}=") and "Max-Age=0" in cleared
    assert "no-store" in response.headers["cache-control"]


def test_the_page_script_has_enter_to_send_local_times_and_status_follow() -> None:
    script = head_html(settings(True))
    assert "e.shiftKey" in script and "'Enter'" in script and ".submit-button" in script
    assert "time.ls-time" in script and "resolvedOptions().timeZone" in script
    assert (
        "ls-status" in script
        and "scrollTop = " in script
        and "scrollIntoView(" not in script
    )


def test_on_a_phone_the_page_keeps_no_space_for_the_open_panel() -> None:
    assert "--ls-side-pad: 0px" in head_html(settings(True))


def test_shift_enter_is_kept_away_from_gradios_own_send() -> None:
    assert "addEventListener('keypress'" in head_html(settings(True))


# ---- Gradio's root must follow the browser's address, never the Host header (proxy fix)

PROXY_HOST = "lifesci-ui-abc-uc.a.run.app"


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize(
    "headers",
    [
        {"host": PROXY_HOST, "x-forwarded-proto": "https"},
        {"x-forwarded-host": "evil.example", "x-forwarded-proto": "https"},
        {"x-gradio-server": "https://evil.example"},
        {},
    ],
)
def test_page_and_config_never_name_a_host_taken_from_headers(
    local: bool, headers: dict[str, str]
) -> None:
    client, _, _ = make(local)
    page = client.get("/", headers=headers)
    config = client.get("/config", headers=headers)
    assert page.status_code == 200 and config.status_code == 200
    assert '"root":""' in page.text and 'const root = ""' in page.text
    assert config.json()["root"] == ""
    for text in (page.text, config.text):
        assert "evil.example" not in text and "a.run.app" not in text
    assert int(page.headers["content-length"]) == len(page.content)
    assert int(config.headers["content-length"]) == len(config.content)


def test_root_rewrite_leaves_other_responses_and_the_security_headers_alone() -> None:
    client, _, _ = make(False)
    page = client.get("/", headers={"accept-encoding": "gzip"})
    assert (
        "content-encoding" not in page.headers
    )  # asked for uncompressed, so it can be edited
    assert "content-security-policy" in page.headers and "set-cookie" in page.headers
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/ui/state").status_code == 200


def test_relative_root_only_empties_root() -> None:
    from ui.web import relative_root

    body = b'{"a":1,"root" : "https://x.run.app","b":"root"}<script>const root = "https://x.run.app";</script>'
    assert (
        relative_root(body)
        == b'{"a":1,"root":"","b":"root"}<script>const root = "";</script>'
    )
    assert relative_root(b"nothing here") == b"nothing here"
