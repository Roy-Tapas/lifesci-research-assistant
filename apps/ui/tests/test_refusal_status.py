"""The Status panel after a refusal (B). A question that did not run, or stopped early, must say so:
never "Waiting for the run to start", which was left on screen after a daily limit refusal. Covers
every reason code the API gives and every failure the page itself can raise."""

import asyncio
from typing import Any

import httpx
import pytest
from test_ui import (
    OK,
    RUN,
    SESSION,
    VISITOR,
    api,
    collect,
    ev,
    make_client,
    sse,
)
from ui import render
from ui.app import Update, run_question
from ui.client import ApiClient, ApiFailure

WAITING = "Waiting for the run to start"
NOW = "2026-12-26T20:14:00Z"


# --- B: the Status panel after a refusal --------------------------------------------------------


def refusing(status: int, code: str | None) -> ApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": str(SESSION), "created_at": NOW})
        if request.url.path == "/v1/allowance":
            return httpx.Response(404, json={})
        return httpx.Response(status, json={"detail": {"code": code}} if code else {})

    return make_client(handler)


REFUSALS = [
    (429, "visitor_limit"),
    (429, "network_limit"),
    (429, "pool_limit"),
    (429, "spend_cap"),
    (429, "link_limit"),
    (410, "link_expired"),
    (410, "link_revoked"),
    (404, "link_unavailable"),
    (429, "kill_switch"),
    (429, "busy"),
    (403, "human_check_required"),
    (429, "quota_exceeded"),
    (503, "screening_unavailable"),
    (422, "validation_error"),
    (409, "idempotency_conflict"),
    (401, "unauthenticated"),
    (404, "not_found"),
    (500, None),
]


@pytest.mark.parametrize(("status", "code"), REFUSALS)
def test_a_refused_question_never_says_it_is_waiting_for_the_run(
    status: int, code: str | None
) -> None:
    last = collect(refusing(status, code))[-1]
    assert WAITING not in last.status
    assert last.status.startswith("_Not started: ") and last.status.endswith("._")


def test_every_reason_code_and_failure_kind_has_a_status_reason() -> None:
    kinds = ["quota", "kill_switch", "screening_unavailable", "validation", "conflict", "unauthenticated", "human_check", "link_unavailable", "not_found", "network", "timeout", "other"]
    for kind in kinds:
        assert render.failure_reason(ApiFailure(kind)), kind  # type: ignore[arg-type]
    for code in render._CODE_REASON:
        assert render.failure_reason(ApiFailure("other", None, code)) == render._CODE_REASON[code]


def test_the_page_side_refusals_say_why_nothing_started() -> None:
    async def go(visitor: Any, human: bool) -> Update:
        updates = [
            u async for u in run_question(api([OK]), "q?", "agentic", [], "", visitor, human)
        ]
        return updates[-1]

    assert "browser could not be identified" in asyncio.run(go(None, True)).status
    assert "person check" in asyncio.run(go(VISITOR, True)).status


def test_a_question_stopped_by_the_safety_check_says_so_in_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": str(SESSION), "created_at": NOW})
        if request.url.path == "/v1/allowance":
            return httpx.Response(404, json={})
        return httpx.Response(202, json={"run_id": str(RUN), "status": "blocked"})

    last = collect(make_client(handler))[-1]
    assert last.status == "_Not started: the safety check stopped the question._"


class _Breaks(httpx.AsyncByteStream):
    """One stage event, then the connection drops."""

    async def __aiter__(self) -> Any:
        yield sse([ev("stage", stage="searching")]).encode()
        raise httpx.ReadError("dropped")


def test_a_stream_that_breaks_after_progress_keeps_the_lines_and_adds_why() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": str(SESSION), "created_at": NOW})
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": str(RUN), "status": "queued"})
        if request.url.path == "/v1/allowance":
            return httpx.Response(404, json={})
        return httpx.Response(200, stream=_Breaks(), headers={"content-type": "text/event-stream"})

    last = collect(make_client(handler))[-1]
    assert last.status == "- Stage: **searching**\n- Stopped: the server could not be reached"


def test_a_connection_lost_before_any_event_is_stopped_not_not_started() -> None:
    """The API took the question, so it may be running: the panel must not say it never started."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": str(SESSION), "created_at": NOW})
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": str(RUN), "status": "queued"})
        if request.url.path == "/v1/allowance":
            return httpx.Response(404, json={})
        raise httpx.ReadError("dropped")

    assert collect(make_client(handler))[-1].status == "- Stopped: the server could not be reached"


def test_a_stream_with_no_outcome_is_not_reported_as_waiting() -> None:
    last = collect(api([]))[-1]  # the stream ended at once, no final event
    assert WAITING not in last.status and "ended without an outcome" in last.status


def test_a_wait_that_ends_in_a_timeout_says_why_in_status() -> None:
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

    last = asyncio.run(asyncio.wait_for(go(), 10))[-1]
    assert last.status == "- Stopped: no answer arrived in time"


class _Hang(httpx.AsyncByteStream):
    async def __aiter__(self) -> Any:
        await asyncio.sleep(3600)
        yield b""
