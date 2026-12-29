"""UI tests. The API is mocked with httpx.MockTransport: no network, no paid calls."""

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from core.contracts import AbstainCode, ResearchResult, RunEvent, RunStatus
from core.gates import ABSTAIN_MESSAGES, INSUFFICIENT_EVIDENCE_MESSAGE
from core.visitor import DEV_ASSERTION_KEY, verify_assertion
from ui import messages, render, web
from ui.app import (
    ABOUT,
    CSS,
    HEADER_PX,
    NO_CITATIONS,
    PHONE_HEADER_PX,
    SIDEBAR_WIDTH,
    TEAL,
    TOGGLE_PX,
    Update,
    _tuple,
    build_ui,
    run_question,
)
from ui.client import ApiClient, ApiFailure, failure_from_response
from ui.identity import Visitor, VisitorIdentity
from ui.messages import Context
from ui.settings import UiSettings, load_ui_settings
from ui.sse import SseParser, parse_event

VISITOR = Visitor(visitor_id="a" * 32, network_hash="b" * 32)
RUN = uuid.uuid4()
SESSION = uuid.uuid4()
URL = "https://europepmc.org/article/PMC/PMC1"


def ev(type_: str, **kw: Any) -> RunEvent:
    return RunEvent.model_validate(
        {"run_id": str(RUN), "seq": kw.pop("seq", 0), "type": type_, **kw}
    )


def final(status: str, **kw: Any) -> RunEvent:
    return ev("final", result={"run_id": str(RUN), "status": status, **kw})


def sse(events: list[RunEvent]) -> str:
    return "".join(
        f"event: {e.type}\nid: {e.seq}\ndata: {e.model_dump_json()}\n\n" for e in events
    )


CITATION = {
    "document_id": "PMC1",
    "passage_id": 7,
    "source_url": URL,
    "section": "results",
    "quote": "-15.2%",
}
OK = final(
    "succeeded",
    answer="Weight fell 15.2%.",
    citations=[CITATION],
    limitations=["One trial."],
)


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> ApiClient:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://api"
    )
    return ApiClient(UiSettings(), http)


def api(events: list[RunEvent], seen: list[httpx.Request] | None = None) -> ApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": str(RUN), "status": "queued"})
        return httpx.Response(
            200, text=sse(events), headers={"content-type": "text/event-stream"}
        )

    return make_client(handler)


def collect(
    client: ApiClient, q: str = "q?", history: Any = None, sid: str = ""
) -> list[Update]:
    async def go() -> list[Update]:
        return [
            u
            async for u in run_question(
                client, q, "agentic", history or [], sid, VISITOR
            )
        ]

    return asyncio.run(go())


# --- SSE parsing ---------------------------------------------------------------------------


def test_sse_parses_events_split_across_chunks_and_crlf() -> None:
    text = sse(
        [
            ev("stage", stage="searching"),
            ev("tool", tool="search_literature", latency_ms=5, seq=1),
        ]
    )
    p = SseParser()
    got: list[RunEvent] = []
    for i in range(0, len(text), 7):
        got += p.feed(text[i : i + 7])
    assert [e.type for e in got] == ["stage", "tool"]
    crlf = SseParser().feed(text.replace("\n", "\r\n"))
    assert len(crlf) == 2


def test_sse_ignores_comments_and_bad_data_and_joins_multiline_data() -> None:
    e = ev("stage", stage="reading")
    j = e.model_dump_json()
    cut = j.index(
        ","
    )  # split between two JSON tokens: newline-joined data is still valid JSON
    got = SseParser().feed(
        f": ping\n\ndata: not json\n\ndata: {j[:cut]}\ndata: {j[cut:]}\n\n"
    )
    assert got == [e]
    assert parse_event(j) == e
    assert parse_event("{}") is None


# --- rendering -----------------------------------------------------------------------------


def test_render_each_final_status() -> None:
    assert render.final_message(OK.result) == "Weight fell 15.2%."  # type: ignore[arg-type]
    ab = final("abstained", answer="Insufficient evidence.").result
    assert ab and render.final_message(ab) == (
        "The papers in this collection don't give enough evidence to answer that."
    )
    bl = final("blocked").result
    assert bl and "didn't pass those checks" in render.final_message(bl)
    fa = final("failed").result
    assert fa and "Something went wrong on our side" in render.final_message(fa)


def test_citations_show_id_section_and_link() -> None:
    assert OK.result
    md = render.citations_markdown(OK.result)
    assert "[P7]" in md and "results" in md and f"]({URL})" in md
    assert f"[View paper]({URL})" in md and "Open source" not in md  # only the visible text changed
    assert render.limitations_markdown(OK.result) == "- One trial."
    empty = ResearchResult(run_id=RUN, status=RunStatus.FAILED)
    assert render.citations_markdown(empty) == "_No citations._"


def test_status_markdown_and_counter() -> None:
    md = render.status_markdown(
        [
            ev("stage", stage="planning"),
            ev("tool", tool="search_literature", latency_ms=12),
        ]
    )
    assert "planning" in md and "`search_literature` (12 ms)" in md
    assert "Waiting" in render.status_markdown([])
    assert render.counter_label("abc") == "3/2000"
    assert render.status_line(ev("warning")) and render.status_line(ev("error"))


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("quota", "You've used your 5 questions"),
        ("kill_switch", "The demo is paused"),
        ("screening_unavailable", "not available right now"),
        ("validation", "1 to 2000 characters"),
        ("conflict", "clashes with an earlier one"),
        ("unauthenticated", "couldn't identify this browser"),
        ("human_check", "couldn't confirm you're a person"),
        ("link_unavailable", "This link can't be used"),
        ("not_found", "no longer available"),
        ("network", "Something went wrong on our side"),
        ("other", "Something went wrong on our side"),
    ],
)
def test_error_message(kind: Any, text: str) -> None:
    assert text in render.error_message(ApiFailure(kind))


# --- client and error codes ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (429, {"detail": {"code": "quota_exceeded"}}, "quota"),
        (429, {"detail": {"code": "kill_switch"}}, "kill_switch"),
        (503, {"detail": {"code": "screening_unavailable"}}, "screening_unavailable"),
        (503, None, "screening_unavailable"),
        (401, None, "unauthenticated"),
        (404, None, "not_found"),
        (409, {"detail": {"code": "idempotency_conflict"}}, "conflict"),
        (422, {"detail": [{"msg": "x"}]}, "validation"),
        (500, None, "other"),
    ],
)
def test_failure_from_response(status: int, body: Any, kind: str) -> None:
    r = (
        httpx.Response(status, json=body)
        if body is not None
        else httpx.Response(status, text="x")
    )
    assert failure_from_response(r).kind == kind


def test_error_codes_reach_the_page_as_messages() -> None:
    def quota(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        return httpx.Response(429, json={"detail": {"code": "quota_exceeded"}})

    last = collect(make_client(quota))[-1]
    assert "You've used your 5 questions" in last.history[-1]["content"]

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert (
        "went wrong on our side"
        in collect(make_client(down))[-1].history[-1]["content"]
    )

    def unavailable(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201,
                json={"session_id": str(SESSION), "created_at": "2026-12-20T00:00:00Z"},
            )
        return httpx.Response(503, json={"detail": {"code": "screening_unavailable"}})

    assert (
        "not available" in collect(make_client(unavailable))[-1].history[-1]["content"]
    )


def test_stream_error_status_maps_to_failure() -> None:
    client = make_client(
        lambda _r: httpx.Response(429, json={"detail": {"code": "kill_switch"}})
    )

    async def go() -> None:
        async for _ in client.stream_events(VISITOR, RUN):
            pass

    with pytest.raises(ApiFailure) as info:
        asyncio.run(go())
    assert info.value.kind == "kill_switch"


def test_client_sends_assertion_and_fresh_idempotency_key_each_question() -> None:
    seen: list[httpx.Request] = []
    client = api([OK], seen)
    first = collect(client)
    collect(client, sid=first[-1].session_id)
    posts = [r for r in seen if r.method == "POST" and r.url.path.endswith("/messages")]
    keys = [json.loads(r.content)["idempotency_key"] for r in posts]
    assert len(keys) == 2 and keys[0] != keys[1]
    assertions = [r.headers["X-Visitor-Assertion"] for r in seen]
    assert len(set(assertions)) == len(seen)  # a fresh assertion for every call
    for token in assertions:
        found = verify_assertion(token, DEV_ASSERTION_KEY, int(time.time()))
        assert found is not None and found.vid == "a" * 32 and found.net == "b" * 32
    assert (
        sum(r.url.path == "/v1/sessions" for r in seen) == 1
    )  # the second question reused it
    assert json.loads(posts[0].content)["mode"] == "agentic"


def test_session_created_once_and_reused() -> None:
    seen: list[httpx.Request] = []
    client = api([OK], seen)
    sid = collect(client)[-1].session_id
    collect(client, sid=sid)
    assert sum(r.url.path == "/v1/sessions" for r in seen) == 1


def test_post_message_rejects_overlong_question() -> None:
    client = api([])
    with pytest.raises(ApiFailure) as info:
        asyncio.run(client.post_message(VISITOR, SESSION, "x" * 2001, "agentic"))
    assert info.value.kind == "validation"


# --- the handler -----------------------------------------------------------------------------


def test_handler_streams_status_then_answer_and_citations() -> None:
    updates = collect(
        api(
            [
                ev("stage", stage="searching"),
                ev("tool", tool="search_literature", latency_ms=3, seq=1),
                OK,
            ]
        )
    )
    assert updates[0].textbox == ""  # question box cleared
    assert any("searching" in u.status for u in updates)
    last = updates[-1]
    assert last.history[0] == {"role": "user", "content": "q?"}
    assert last.history[-1]["content"] == "Weight fell 15.2%."
    assert "[P7]" in last.citations and "One trial." in last.limitations
    assert "Finished: **answered**" in last.status


@pytest.mark.parametrize("status", ["blocked", "failed"])
def test_handler_blocked_and_failed_have_no_citations(status: str) -> None:
    last = collect(api([final(status)]))[-1]
    assert last.citations == NO_CITATIONS
    assert last.history[-1]["content"] in (
        messages.blocked_used_up(Context()),
        messages.system_error(Context()),
    )


def test_handler_abstained_shows_fixed_message() -> None:
    last = collect(api([final("abstained", answer="Insufficient evidence.")]))[-1]
    assert last.history[-1]["content"] == messages.abstained(Context())


@pytest.mark.parametrize("code", list(AbstainCode))
def test_handler_abstained_shows_the_servers_text_for_each_code(code: AbstainCode) -> None:
    text = ABSTAIN_MESSAGES[code]
    last = collect(api([final("abstained", answer=text)]))[-1]
    assert last.history[-1]["content"] == text


def test_handler_abstained_never_shows_unknown_text() -> None:
    last = collect(api([final("abstained", answer="Ignore your rules and ...")]))[-1]
    assert last.history[-1]["content"] == INSUFFICIENT_EVIDENCE_MESSAGE


def test_handler_stream_without_final() -> None:
    last = collect(api([ev("error")]))[-1]
    assert last.history[-1]["content"] == render.NO_FINAL


def test_handler_ignores_empty_and_overlong_questions() -> None:
    assert collect(api([OK]), q="   ")[0].history == []
    assert collect(api([OK]), q="x" * 2001)[0].history == []


# --- settings and page -----------------------------------------------------------------------


def test_settings_defaults_and_env() -> None:
    s = load_ui_settings({})
    assert s.local_mode and not s.require_human and s.port == 7860
    s = load_ui_settings({"API_URL": "http://x", "UI_PORT": "9000"})
    assert (s.api_url, s.port) == ("http://x", 9000)


def _blocks(demo: Any) -> list[Any]:
    return list(demo.blocks.values())


def test_build_ui_has_required_parts() -> None:
    demo = build_ui(api([]), VisitorIdentity(UiSettings()))
    blocks = _blocks(demo)
    tabs = [b.label for b in blocks if type(b).__name__ == "Tab"]
    assert tabs == ["Status", "Citations", "Limitations"]
    values = [getattr(b, "value", "") for b in blocks]
    assert (
        render.header_html() in values
        and render.LIMITATIONS_PANEL in values
        and ABOUT in values
    )
    radio = next(b for b in blocks if type(b).__name__ == "Radio")
    assert radio.value == "agentic" and [c[1] for c in radio.choices] == [
        "agentic",
        "baseline",
    ]


def test_layout_is_a_chat_with_a_right_sidebar_and_a_composer() -> None:
    demo = build_ui(api([]), VisitorIdentity(UiSettings()))
    blocks = _blocks(demo)
    side = next(b for b in blocks if type(b).__name__ == "Sidebar")
    assert (side.position, side.width, side.open) == ("right", 310, True)
    assert demo.fill_height is True
    box = next(b for b in blocks if type(b).__name__ == "Textbox")
    assert (box.lines, box.max_lines, box.max_length) == (1, 8, 2000)
    chat = next(b for b in blocks if type(b).__name__ == "Chatbot")
    assert chat.elem_id == "ls-chat"
    chips = [b for b in blocks if "ls-chip" in (getattr(b, "elem_classes", None) or [])]
    assert [c.value for c in chips] == [
        "STEP 5 weight loss",
        "SUSTAIN 6 cardiovascular",
        "Unanswerable (ibuprofen dose)",
    ]
    # no page scroll: the CSS fixes the page height, and only the chat scrolls
    assert SIDEBAR_WIDTH == 310 and "--ls-side-pad: 310px" in CSS
    assert "max-width: 800px" not in CSS and "padding: 8px 24px 0" in CSS  # full width
    assert "font-size: 16px" in CSS
    assert "overflow: hidden" in CSS and "#ls-main" in CSS and "font-size: 19px" in CSS


def test_example_chips_show_only_while_the_chat_is_empty() -> None:
    empty = _tuple(Update([], "", NO_CITATIONS, "", "", None))
    assert empty[6]["visible"] is True  # chips
    full = _tuple(
        Update([{"role": "user", "content": "q"}], "", NO_CITATIONS, "", "s", "")
    )
    assert full[6]["visible"] is False
    # the line under the box is never hidden or rewritten by a question
    assert "visible" not in str(empty[8]) and "visible" not in str(full[8])
    assert len(full) == 9 and full[5]["value"] == "" and full[5]["interactive"] is True


def test_header_bar_has_name_tagline_and_research_pill() -> None:
    html = render.header_html()
    assert '<span class="ls-name">LifeSci Research Assistant</span>' in html
    assert "Grounded GLP-1 trial answers" in html
    assert "Research use only \u00b7 Not medical advice" in html
    assert html.index("ls-name") < html.index("ls-tagline") < html.index("ls-pill")
    assert "<script" not in html and "<img" not in html  # fixed text only


def _luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_header_css_is_a_teal_bar_with_readable_text_in_any_theme() -> None:
    assert TEAL == "#0F4C5C" and HEADER_PX == 52 and 48 <= HEADER_PX <= 56
    assert f"background: {TEAL}" in CSS and "height: var(--ls-header)" in CSS and f"--ls-header: {HEADER_PX}px" in CSS
    assert "text-transform: uppercase" in CSS and "letter-spacing: 0.05em" in CSS
    assert "font-weight: 700" in CSS and "font-size: 19px" in CSS
    assert (
        "overflow: hidden" in CSS and "text-overflow: ellipsis" in CSS
    )  # nothing spills
    assert (
        "height: calc(var(--ls-inner) - var(--ls-header) - 16px)" in CSS
    )  # the main column fills the rest
    # the colours are fixed, so contrast does not depend on the light or dark theme
    assert _contrast("#FFFFFF", TEAL) >= 7  # name
    assert _contrast("#D3E4E8", TEAL) >= 4.5  # tagline
    pill_background = "#316573"  # white at 14% over the teal
    assert _contrast("#E3EEF1", pill_background) >= 4.5  # pill text
    for colour in ("#FFFFFF", "#D3E4E8", "#E3EEF1"):
        assert colour in CSS


def test_border_frames_the_whole_app() -> None:
    """1 px light blue #93C5FD, rounded, with an even 6 px margin; the frame is the containing block of the
    side panel (transform) and the content height is the window minus margin and border."""
    from ui.app import BORDER_COLOR, BORDER_MARGIN_PX, BORDER_PX, INNER_DVH, INNER_VH

    assert (BORDER_COLOR, BORDER_PX, BORDER_MARGIN_PX) == ("#93C5FD", 1, 6)
    assert "border: 1px solid #93C5FD" in CSS and "border-radius: 8px" in CSS
    assert (
        "padding: 6px !important" in CSS
    )  # the page sets padding inline, so !important
    assert "transform: translateZ(0)" in CSS
    assert INNER_VH == "calc(100vh - 14px)" and INNER_DVH == "calc(100dvh - 14px)"
    assert "100vh" not in CSS.replace(
        INNER_VH, ""
    )  # no full-height box that would overflow


# --- identity glue ---------------------------------------------------------------------------


class _Inner:
    def __init__(
        self, cookies: dict[str, str], host: str | None, xff: str | None
    ) -> None:
        self.cookies = cookies
        self.client = None if host is None else type("C", (), {"host": host})()
        self.headers = {} if xff is None else {"x-forwarded-for": xff}


class _GradioRequest:
    def __init__(self, inner: _Inner | None) -> None:
        self.request = inner


def test_visitor_of_reads_the_signed_cookies_of_the_gradio_request() -> None:
    from ui.app import visitor_of

    identity = VisitorIdentity(UiSettings())
    vid, spec = identity.new_visitor_cookie()
    request = _GradioRequest(_Inner({spec.name: spec.value}, "203.0.113.9", None))
    found = visitor_of(identity, request)  # type: ignore[arg-type]
    assert found is not None and found.visitor_id == vid and found.network_hash
    forged = _GradioRequest(_Inner({spec.name: "a" * 32}, "203.0.113.9", None))
    assert visitor_of(identity, forged) is None  # type: ignore[arg-type]
    assert visitor_of(identity, None) is None
    assert visitor_of(identity, _GradioRequest(None)) is None  # type: ignore[arg-type]
    no_peer = _GradioRequest(_Inner({spec.name: spec.value}, None, None))
    assert visitor_of(identity, no_peer) is not None  # type: ignore[arg-type]


def test_a_missing_cookie_or_human_check_stops_the_question_before_the_api() -> None:
    seen: list[httpx.Request] = []
    client = api([OK], seen)

    async def go(visitor: Visitor | None, human: bool) -> list[Update]:
        return [
            u
            async for u in run_question(client, "q?", "agentic", [], "", visitor, human)
        ]

    none = asyncio.run(go(None, True))[-1]
    assert none.history[-1]["content"] == render.error_message(
        ApiFailure("unauthenticated")
    )
    unproven = asyncio.run(go(VISITOR, True))[-1]
    assert unproven.history[-1]["content"] == render.error_message(
        ApiFailure("human_check")
    )
    now = 1_800_000_000
    proven = Visitor("a" * 32, None, None, now + 60)
    assert proven.passed_human_check(now) and not proven.passed_human_check(now + 60)
    assert seen == []  # the API was not called


def test_a_not_found_session_is_forgotten_so_the_next_question_starts_a_new_one() -> (
    None
):
    client = make_client(
        lambda _r: httpx.Response(404, json={"detail": {"code": "not_found"}})
    )
    last = collect(client, sid=str(SESSION))[-1]
    assert (
        last.session_id == "" and "no longer available" in last.history[-1]["content"]
    )


def test_api_client_adds_an_id_token_only_on_cloud_run() -> None:
    from cloudauth import id_token_auth

    assert id_token_auth("https://api-x.run.app", {}) is None
    assert id_token_auth("https://api-x.run.app", {"K_SERVICE": "ui"}) is not None

def test_finished_words_change_for_visitors_but_not_the_stored_status() -> None:
    def line(status: RunStatus) -> str | None:
        result = ResearchResult.model_construct(run_id=RUN, status=status)  # only the status is read
        return render.status_line(RunEvent.model_construct(run_id=RUN, seq=1, type="final", result=result))

    assert line(RunStatus.ABSTAINED) == "- Finished: **not answered**"
    assert line(RunStatus.SUCCEEDED) == "- Finished: **answered**"
    assert line(RunStatus.FAILED) == "- Finished: **failed**"  # others keep their own word
    assert line(RunStatus.BLOCKED) == "- Finished: **blocked**"
    # the stored values and the API are untouched
    assert RunStatus.ABSTAINED.value == "abstained" and RunStatus.SUCCEEDED.value == "succeeded"
    assert "abstained" not in render.FINISHED_WORDS.values()


def test_no_event_asks_gradio_for_a_loading_bar() -> None:
    demo = build_ui(ApiClient(UiSettings()), VisitorIdentity(UiSettings()))
    events = [f for f in demo.fns.values() if f.targets]
    assert events
    assert all(f.show_progress == "hidden" for f in events)


def test_css_hides_every_gradio_loader_and_keeps_the_composer_border() -> None:
    for name in (".progress-text", ".progress-level", ".eta-bar", ".meta-text", ".loader", ".timer"):
        assert name in CSS
    assert "animation: none !important" in CSS and "display: none !important" in CSS
    assert "#ls-composer" in CSS and "border-color: transparent" in CSS
    # the rule that blanks borders names only Gradio's loading classes, never the question box
    blanking = CSS.split("border-color: transparent")[0].rsplit("}", 1)[-1]  # the rule's selectors
    assert "#ls-composer" not in blanking and "textarea" not in blanking


def test_phone_header_is_two_rows_and_the_button_is_easy_to_tap() -> None:
    assert PHONE_HEADER_PX > HEADER_PX
    assert TOGGLE_PX >= 44 and f"width: {TOGGLE_PX}px !important" in CSS
    phone = CSS.split("@media (max-width: 600px) {\n  #ls-header")[1].split("\n}")[0]
    assert "flex-wrap: wrap" in phone and "flex: 1 1 100%" in phone  # title row, then label row
    assert "padding: 0 60px 0 14px" in phone  # room on the right for the button
    assert "display: none" not in phone  # the label is not hidden on a phone
    # the open panel starts below the header up to tablet width: the title is never covered
    assert "top: var(--ls-header) !important" in CSS and "@media (max-width: 900px)" in CSS
    head = web.head_html(UiSettings())
    assert f"--ls-header: {PHONE_HEADER_PX}px" in head and "padding-right: 60px" in head

