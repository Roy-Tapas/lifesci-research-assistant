"""Attack tests against the UI service (ADR 0019; docs/attack-test-plan.md). No network, no paid calls.

Forged cookies, spoofed forwarding headers, reused Turnstile tokens, oversized bodies, closed
upload routes, and markup or links planted in an answer, a limitation or a quote."""

import base64
import json
import uuid
from collections.abc import Iterator
from typing import Any

import gradio as gr
import httpx
import pytest
from core.contracts import Citation, ResearchResult, RunStatus
from core.visitor import sign_token
from pydantic import BaseModel, SecretStr
from starlette.testclient import TestClient
from ui import render
from ui.client import ApiClient
from ui.identity import HUMAN_COOKIE, LINK_COOKIE, VISITOR_COOKIE, VisitorIdentity
from ui.settings import UiSettings
from ui.turnstile import TEST_SECRET_PASS, TEST_SITE_KEY_PASS, VerifyResult
from ui.web import MAX_REQUEST_BODY, create_web_app

COOKIE_SECRET = "s" * 40


@pytest.fixture(autouse=True)
def light_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ui.web.build_ui", lambda _client, _identity: gr.Blocks())


class CloudflareLike:
    """Behaves like siteverify: a token passes once, a second use is `timeout-or-duplicate`."""

    def __init__(self) -> None:
        self.used: set[str] = set()
        self.calls = 0

    async def verify(self, token: str) -> VerifyResult:
        self.calls += 1
        if not token.startswith("good-") or token in self.used:
            code = "timeout-or-duplicate" if token in self.used else "invalid-input-response"
            return VerifyResult(passed=False, reason=code)
        self.used.add(token)
        return VerifyResult(passed=True, reason="ok")


def production(**kw: Any) -> UiSettings:
    return UiSettings(
        local_mode=False,
        assertion_key=SecretStr("a" * 40),
        cookie_secret=SecretStr(COOKIE_SECRET),
        turnstile_site_key=TEST_SITE_KEY_PASS,
        turnstile_secret=SecretStr(TEST_SECRET_PASS),
        **kw,
    )


def make(
    verifier: CloudflareLike | None = None, **kw: Any
) -> tuple[TestClient, VisitorIdentity]:
    settings = production(**kw)
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(404)),
        base_url="http://api",
    )
    identity = VisitorIdentity(settings)
    app = create_web_app(settings, ApiClient(settings, http), verifier or CloudflareLike(), identity)
    return TestClient(app, base_url="https://testserver"), identity


def post(client: TestClient, path: str, body: object, **headers: str) -> Any:
    return client.post(
        path,
        content=json.dumps(body),
        headers={"content-type": "application/json", **headers},
    )


def b64(obj: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


# --- 1.7: forged cookies ------------------------------------------------------------------


class _Loose(BaseModel):
    model_config = {"extra": "allow"}


@pytest.mark.parametrize(
    "payload",
    [
        {"vid": "a" * 32, "iat": 1, "admin": True},  # extra field
        {"vid": "../../etc/passwd", "iat": 2_000_000_000},  # not a visitor id
        {"vid": "A" * 32, "iat": 2_000_000_000},  # upper case: not what we issue
        {"vid": "a" * 32},  # no issue time
        {"vid": 12345, "iat": 2_000_000_000},
    ],
)
def test_a_cookie_with_the_right_signature_but_the_wrong_shape_is_replaced(
    payload: dict[str, Any],
) -> None:
    client, _ = make()
    forged = sign_token(_Loose(**payload), COOKIE_SECRET, "cookie-visitor")
    client.cookies.set(VISITOR_COOKIE, forged, domain="testserver.local")
    response = client.get("/")
    assert VISITOR_COOKIE in response.headers["set-cookie"]  # a fresh one was issued


def test_cookie_junk_never_crashes_the_page() -> None:
    client, _ = make()
    for junk in ["", ".", "a.b", "a" * 5000, "%00", "{}", b64({}) + "." + b64({})]:
        client.cookies.clear()
        client.cookies.set(VISITOR_COOKIE, junk, domain="testserver.local")
        client.cookies.set(HUMAN_COOKIE, junk, domain="testserver.local")
        client.cookies.set(LINK_COOKIE, junk, domain="testserver.local")
        assert client.get("/").status_code == 200
        assert client.get("/ui/state").json() == {"human": False, "link": False}


def test_a_human_cookie_for_another_visitor_gives_no_human_claim() -> None:
    a, _ = make()
    b, _ = make()
    a.get("/")
    b.get("/")
    assert post(a, "/ui/human", {"token": "good-1"}).status_code == 200
    b.cookies.set(HUMAN_COOKIE, a.cookies[HUMAN_COOKIE], domain="testserver.local")
    assert b.get("/ui/state").json()["human"] is False


# --- 1.9: spoofed forwarding headers ------------------------------------------------------


def test_changing_the_left_hand_forwarded_entries_does_not_buy_new_cookies() -> None:
    """One real network behind our proxy (the right-most entry); the attacker varies the rest."""
    client, _ = make()
    codes = []
    for i in range(34):
        client.cookies.clear()
        spoof = f"10.{i}.0.1, 172.16.{i}.9, 203.0.113.7"
        codes.append(client.get("/", headers={"x-forwarded-for": spoof}).status_code)
    assert codes[:30] == [200] * 30 and codes[30:] == [429] * 4


@pytest.mark.parametrize(
    "header", ["", "garbage", "999.1.1.1", "::g", ",,,", "a, b, c", "1.2.3.4," + "x" * 5000]
)
def test_an_unreadable_forwarded_address_falls_into_one_shared_bucket(header: str) -> None:
    client, _ = make()
    codes = []
    for _ in range(32):
        client.cookies.clear()
        codes.append(client.get("/", headers={"x-forwarded-for": header}).status_code)
    assert 429 in codes[30:] and codes[:30] == [200] * 30


def test_an_ipv6_and_its_mapped_ipv4_form_are_one_network() -> None:
    client, _ = make()
    codes = []
    for i in range(32):
        client.cookies.clear()
        header = "203.0.113.5" if i % 2 else "::ffff:203.0.113.77"
        codes.append(client.get("/", headers={"x-forwarded-for": header}).status_code)
    assert codes[30:] == [429, 429]


# --- 1.18: Turnstile tokens ---------------------------------------------------------------


def test_a_token_works_once_and_a_copy_of_it_does_nothing_for_anyone_else() -> None:
    verifier = CloudflareLike()
    one, _ = make(verifier)
    two, _ = make(verifier)
    one.get("/")
    two.get("/")
    assert post(one, "/ui/human", {"token": "good-A"}).status_code == 200
    stolen = post(two, "/ui/human", {"token": "good-A"})  # the same token, another visitor
    assert stolen.status_code == 403 and stolen.json()["reason"] == "timeout-or-duplicate"
    assert HUMAN_COOKIE not in two.cookies
    again = post(one, "/ui/human", {"token": "good-A"})  # and the same visitor again
    assert again.status_code == 403
    assert one.get("/ui/state").json()["human"] is True  # the earlier pass still stands


@pytest.mark.parametrize(
    "body",
    [{}, {"token": ""}, {"token": 5}, {"token": None}, {"token": ["good-x"]}, [], "good-x", {"token": "x" * 2049}],
)
def test_odd_turnstile_bodies_pass_nothing(body: object) -> None:
    verifier = CloudflareLike()
    client, _ = make(verifier)
    client.get("/")
    response = post(client, "/ui/human", body)
    assert response.status_code in (403, 413) and HUMAN_COOKIE not in client.cookies


def test_a_flood_of_token_guesses_is_rate_limited() -> None:
    verifier = CloudflareLike()
    client, _ = make(verifier)
    client.get("/")
    codes = [post(client, "/ui/human", {"token": f"bad-{i}"}).status_code for i in range(20)]
    assert codes[-1] == 429 and verifier.calls <= 12  # Cloudflare is not asked for every guess


# --- 1.21: size limits and closed routes --------------------------------------------------


def test_a_huge_body_on_any_post_route_is_refused_by_length() -> None:
    client, _ = make()
    client.get("/")
    response = client.post(
        "/gradio_api/queue/join",
        content=b"x" * (MAX_REQUEST_BODY + 1),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413


def test_a_streamed_body_with_no_length_is_cut_off() -> None:
    client, _ = make()
    client.get("/")

    def chunks() -> Iterator[bytes]:
        for _ in range(MAX_REQUEST_BODY // 10_000 + 20):
            yield b"x" * 10_000

    assert client.post("/ui/human", content=chunks()).status_code == 413


@pytest.mark.parametrize(
    "path", ["/gradio_api/upload", "/gradio_api/upload_progress", "/upload", "/upload/x"]
)
def test_the_upload_routes_are_closed(path: str) -> None:
    client, _ = make()
    client.get("/")
    for method in ("POST", "GET", "PUT"):
        response = client.request(method, path, files={"files": ("a.txt", b"x" * 1000)})
        assert response.status_code == 404, (method, path)


def test_the_page_and_its_health_check_are_not_blocked_by_the_limits() -> None:
    client, _ = make()
    assert client.get("/").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.post(
        "/gradio_api/queue/join", content=b"x" * 1000, headers={"content-type": "application/json"}
    ).status_code != 413


# --- 1.23: links, images and markup in model text -----------------------------------------

HOSTILE_ANSWER = (
    "Weight fell [P1]. See [the trial](https://evil.example/steal?c=1) and "
    "![pixel](https://evil.example/p.png) or [ref][1] <script>alert(1)</script> "
    "<img src=x onerror=alert(2)> https://evil.example/bare www.evil.example/x "
    "<a href=\"javascript:alert(3)\">x</a> [P1](https://evil.example/tag)\n\n"
    "[1]: https://evil.example/ref"
)


def test_an_answer_has_no_link_no_image_no_tag_and_no_clickable_address() -> None:
    shown = render.inert(HOSTILE_ANSWER)
    assert "](" not in shown or "`" in shown
    for danger in ("<script", "<img", "<a ", "![", "](https", "](javascript", "[1]:"):
        assert danger not in shown, danger
    assert "[P1]" in shown  # citation tags survive, also when someone tried to link them
    assert "`https://evil.example/bare`" in shown and "`www.evil.example/x`" in shown
    assert "the trial" in shown and "pixel" in shown  # the words stay, the links go


def test_the_final_message_limitations_and_citations_are_all_inert() -> None:
    citation = Citation(
        document_id="PMC1 <b>x</b>",
        passage_id=1,
        source_url="https://europepmc.org/article/PMC/PMC1)[x](javascript:alert(1)",  # type: ignore[arg-type]
        section="results ![x](https://evil.example/s.png)",
        quote="A quote [click](https://evil.example/q) <script>1</script> ![y](https://evil.example/y.png)",
    )
    result = ResearchResult(
        run_id=uuid.uuid4(),
        status=RunStatus.SUCCEEDED,
        answer=HOSTILE_ANSWER,
        citations=[citation],
        limitations=["Limit [more](https://evil.example/l) <iframe src=x></iframe>"],
    )
    pages = [
        render.final_message(result),
        render.citations_markdown(result),
        render.limitations_markdown(result),
    ]
    for page in pages:
        for danger in ("<script", "<iframe", "<img", "<b>", "![", "](javascript", "evil.example/q)", "evil.example/l)"):
            assert danger not in page, (danger, page)
    panel = render.citations_markdown(result)
    assert panel.count("](") == 1  # only our own "View paper" link
    target = panel.split("](")[1].split(")  \n")[0]
    assert target.startswith("https://europepmc.org/") and not set(target) & set("() \t\n")


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "data:text/html,<b>", "file:///etc/passwd", "ftp://x/y", "https://", "//evil.example", ""]
)
def test_only_http_and_https_addresses_become_links(url: str) -> None:
    assert render.safe_url(url) is None


def test_a_normal_source_address_is_left_alone() -> None:
    url = "https://europepmc.org/article/PMC/PMC1234567"
    assert render.safe_url(url) == url


def test_inert_leaves_plain_science_text_alone() -> None:
    text = "Semaglutide 2.4 mg gave -15.2% (95% CI -16.9 to -13.5) vs -2.6% [P1], [P2]; n<100 & p>0.05."
    assert render.inert(text).replace("&lt;", "<").replace("&gt;", ">") == text


def test_the_chat_component_keeps_its_own_html_sanitising_on() -> None:
    from ui.app import build_ui
    from ui.identity import VisitorIdentity as Identity

    demo = build_ui(
        ApiClient(production(), httpx.AsyncClient(base_url="http://api")), Identity(production())
    )
    chats = [b for b in demo.blocks.values() if isinstance(b, gr.Chatbot)]
    assert chats and all(getattr(c, "sanitize_html", True) is True for c in chats)
    assert all(getattr(c, "render_markdown", True) for c in chats)


def test_the_csp_allows_no_outside_images_connections_or_frames() -> None:
    client, _ = make()
    csp = client.get("/").headers["content-security-policy"]
    directives = {d.split(" ")[0]: d for d in csp.split("; ")}
    assert directives["img-src"] == "img-src 'self' data: blob:"  # a planted image cannot call out
    assert directives["connect-src"] == "connect-src 'self'"
    assert directives["frame-src"] == "frame-src https://challenges.cloudflare.com"
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
