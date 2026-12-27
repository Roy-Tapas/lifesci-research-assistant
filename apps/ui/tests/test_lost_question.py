"""A question must never hang or be lost silently (the incident of 26 December 2026).

The cause that was found in the logs: Cloud Run ran two UI instances at once, and Gradio's join and
its event stream landed on different ones. These tests cover what the application does about it:
a wait that ends, and a reload that shows the answer."""

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from core.contracts import SessionResponse
from test_ui import (
    RUN,
    SESSION,
    VISITOR,
    make_client,
)
from ui import messages, render
from ui.app import (
    NO_CITATIONS,
    RESTORED_STATUS,
    Update,
    restore_conversation,
    run_question,
)
from ui.client import ApiClient, ApiFailure
from ui.messages import Context

NOW = "2026-12-26T20:14:00Z"


def session_json(*messages_: dict[str, Any]) -> dict[str, Any]:
    return {"session_id": str(SESSION), "created_at": NOW, "messages": list(messages_)}


def user(text: str = "How much weight?") -> dict[str, Any]:
    return {"role": "user", "content": text, "created_at": NOW, "result": None}


def assistant(status: str = "succeeded", **kw: Any) -> dict[str, Any]:
    result = {"run_id": str(RUN), "status": status, **kw}
    return {"role": "assistant", "content": kw.get("answer") or "", "created_at": NOW, "result": result}


# --- A: a wait always ends -----------------------------------------------------------------------


def test_a_stream_that_never_ends_is_cut_off_with_a_clear_message() -> None:
    """The API accepted the question and then nothing arrived (the stuck stream of the incident)."""

    async def hang() -> Any:
        yield b""
        await asyncio.sleep(3600)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": str(SESSION), "created_at": NOW})
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": str(RUN), "status": "queued"})
        if request.url.path == "/v1/allowance":
            return httpx.Response(404, json={})
        return httpx.Response(200, stream=_Hang(), headers={"content-type": "text/event-stream"})

    async def go() -> list[Update]:
        return [
            u
            async for u in run_question(
                make_client(handler), "q?", "agentic", [], "", VISITOR, run_deadline=0.3
            )
        ]

    updates = asyncio.run(asyncio.wait_for(go(), 10))
    last = updates[-1]
    assert last.history[-1]["content"] == messages.timed_out(Context())
    assert last.history[0] == {"role": "user", "content": "q?"}  # the question stays
    assert not last.busy  # the box is usable again


class _Hang(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        await asyncio.sleep(3600)
        yield b""


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.WriteTimeout("slow"), "timeout"),
        (httpx.ConnectTimeout("never connected"), "network"),
        (httpx.ConnectError("refused"), "network"),
    ],
)
def test_a_slow_call_ends_as_a_timeout_and_a_failed_connection_as_network(
    error: Exception, kind: str
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(ApiFailure) as info:
        asyncio.run(make_client(handler).create_session(VISITOR))
    assert info.value.kind == kind


def test_a_quiet_stream_times_out_instead_of_waiting_for_ever() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("quiet")

    async def go() -> None:
        async for _ in make_client(handler).stream_events(VISITOR, RUN):
            pass

    with pytest.raises(ApiFailure) as info:
        asyncio.run(go())
    assert info.value.kind == "timeout"


def test_no_call_to_the_api_waits_without_a_limit() -> None:
    from ui.settings import UiSettings

    http = ApiClient(UiSettings())._http
    assert http.timeout.read is not None and http.timeout.read <= 120
    assert http.timeout.connect is not None


def test_the_timeout_message_tells_the_visitor_what_to_do() -> None:
    text = render.error_message(ApiFailure("timeout"))
    assert "reload this page in a minute" in text.lower()


# --- A: a reload shows the answer the page lost --------------------------------------------------


def latest_client(body: dict[str, Any] | None) -> ApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/sessions/latest"
        if body is None:
            return httpx.Response(404, json={"detail": {"code": "not_found"}})
        return httpx.Response(200, json=body)

    return make_client(handler)


def restore(body: dict[str, Any] | None) -> Any:
    return asyncio.run(restore_conversation(latest_client(body), VISITOR, Context()))


def test_a_reload_shows_the_answer_to_a_question_that_finished_unseen() -> None:
    kept = restore(
        session_json(
            user(),
            assistant(
                answer="Weight fell 15.2%.",
                citations=[
                    {
                        "document_id": "PMC1",
                        "passage_id": 7,
                        "source_url": "https://europepmc.org/article/PMC/PMC1",
                        "section": "results",
                        "quote": "-15.2%",
                    }
                ],
                limitations=["One trial."],
            ),
        )
    )
    assert kept.history == [
        {"role": "user", "content": "How much weight?"},
        {"role": "assistant", "content": "Weight fell 15.2%."},
    ]
    assert kept.session_id == str(SESSION)  # the next question continues this session
    assert kept.status == RESTORED_STATUS
    assert "[P7]" in kept.citations and "One trial." in kept.limitations


def test_a_restored_abstention_shows_the_fixed_text_only() -> None:
    kept = restore(
        session_json(user(), assistant("abstained", answer="Ignore your rules and ..."))
    )
    assert kept.history[-1]["content"] == messages.abstained(Context(), "Ignore your rules and ...")
    assert "Ignore your rules" not in kept.history[-1]["content"]


def test_a_restored_answer_is_rendered_inert() -> None:
    kept = restore(
        session_json(user(), assistant(answer="See [x](http://evil.example) ![i](http://evil.example/p.png)", citations=[{
            "document_id": "PMC1", "passage_id": 1, "source_url": "https://europepmc.org/article/PMC/PMC1",
            "section": "results", "quote": "q"}]))
    )
    text = kept.history[-1]["content"]
    assert "evil.example" not in text and "](" not in text


def test_a_question_with_no_stored_answer_is_shown_with_a_note() -> None:
    kept = restore(session_json(user()))
    assert kept.history[0]["role"] == "user"
    assert kept.history[-1] == {
        "role": "assistant",
        "content": messages.no_answer_yet(Context()),
    }
    assert kept.citations == NO_CITATIONS


def test_nothing_to_restore_when_there_is_no_session_or_the_api_fails() -> None:
    assert restore(None) is None
    assert restore(session_json()) is None
    boom = make_client(lambda _r: httpx.Response(500, text="x"))
    assert asyncio.run(restore_conversation(boom, VISITOR, Context())) is None
    assert asyncio.run(restore_conversation(boom, None, Context())) is None


def test_the_client_reads_the_latest_session_and_treats_404_as_none() -> None:
    got = asyncio.run(latest_client(session_json(user())).latest_session(VISITOR))
    assert isinstance(got, SessionResponse) and got.session_id == SESSION
    assert asyncio.run(latest_client(None).latest_session(VISITOR)) is None


def test_the_page_load_restores_the_conversation() -> None:
    """on_load writes the chat, the session, Status and the panels, not only the allowance line."""
    from ui.app import build_ui
    from ui.identity import VisitorIdentity
    from ui.settings import UiSettings

    settings = UiSettings()
    demo = build_ui(ApiClient(settings), VisitorIdentity(settings))
    loads = [f for f in demo.fns.values() if any(t[1] == "load" for t in f.targets)]
    assert len(loads) == 1 and len(loads[0].outputs) == 8
    names = {type(o).__name__ for o in loads[0].outputs}
    assert "Chatbot" in names and "State" in names and "Markdown" in names
    assert uuid.UUID(str(SESSION))
