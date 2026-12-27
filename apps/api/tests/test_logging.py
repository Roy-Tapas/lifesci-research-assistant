"""No question text, answer, token, link key or IP address reaches a log line (ADR 0019).

The test runs a whole question through the API and the UI handler with sentinel values and every
logger captured as the cloud JSON formatter would print it."""

import io
import logging
from collections.abc import Iterator

import httpx
import pytest
from api import admin
from core import logs
from ui.app import run_question
from ui.client import ApiClient
from ui.identity import Visitor as UiVisitor
from ui.settings import UiSettings

from .conftest import Env, new_session, post_message, stream
from .test_visitors import VID_A, As, client_for, prod  # noqa: F401

pytestmark = pytest.mark.asyncio

QUESTION = "SENTINELQUESTION does metformin help my aunt Zelda"
IP = "203.0.113.77"


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logs.JsonFormatter("all"))
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    names = ("api", "ui", "lifesci_agent", "lifesci_mcp", "core", "httpx", "uvicorn")
    saved = {n: logging.getLogger(n).level for n in names}
    for n in names:
        logging.getLogger(n).setLevel(logging.DEBUG)
    yield out
    root.removeHandler(handler)
    root.setLevel(old_level)
    for n, level in saved.items():
        logging.getLogger(n).setLevel(level)


async def test_a_full_question_leaves_no_sensitive_text_in_the_logs(
    prod: Env,  # noqa: F811
    captured: io.StringIO,
) -> None:
    import psycopg

    with psycopg.connect(prod.url) as conn:
        made = admin.create_link(conn, "Acme")
    secret = made.url.split("#k=")[1].split(".")[1]
    assertion = As(VID_A, net="1" * 32)
    async with client_for(prod, assertion) as c:
        sid = await new_session(c)
        response = await post_message(c, sid, content=QUESTION)
        assert response.status_code == 202
        events = await stream(c, response.json()["run_id"])
        answer = events[-1]["data"]["result"]["answer"]
        await c.post("/v1/links/redeem", json={"key": made.url.split("#k=")[1]})
        await c.get("/v1/allowance", headers={"X-Forwarded-For": IP})
    token = assertion.token()
    text = captured.getvalue()
    assert text, "the run should have logged something"
    for secret_value in (
        QUESTION,
        "SENTINELQUESTION",
        "Zelda",
        answer,
        token,
        secret,
        made.url.split("#k=")[1],
        IP,
    ):
        assert secret_value not in text


async def test_the_ui_handler_logs_the_run_id_and_no_question(
    captured: io.StringIO,
) -> None:
    run = "3b0b4f0e-9b44-4c1f-8f0a-0a1c9b5a7d11"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/sessions":
            return httpx.Response(
                201, json={"session_id": run, "created_at": "2026-12-20T00:00:00Z"}
            )
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"run_id": run, "status": "queued"})
        if request.url.path.endswith("/allowance"):
            return httpx.Response(500)
        return httpx.Response(
            200, text="", headers={"content-type": "text/event-stream"}
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://api"
    )
    client = ApiClient(UiSettings(), http)
    visitor = UiVisitor("a" * 32, None, None, None)
    async for _ in run_question(client, QUESTION, "agentic", [], "", visitor):
        pass
    text = captured.getvalue()
    assert run in text and "run started" in text
    assert "SENTINELQUESTION" not in text and "Zelda" not in text


async def test_refusals_are_logged_by_code_only(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from api import errors

    caplog.set_level(logging.INFO)
    errors.refused("spend_cap")
    errors.kill_switch()
    codes = [r.code for r in caplog.records if r.getMessage() == "question refused"]  # type: ignore[attr-defined]
    assert codes == ["spend_cap", "kill_switch"]
