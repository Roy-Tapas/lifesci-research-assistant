"""Structured logs: fixed fields, the run id, and nothing that could carry user data."""

import io
import json
import logging
import uuid
from collections.abc import Iterator

import pytest
from core import logs

RUN = "3b0b4f0e-9b44-4c1f-8f0a-0a1c9b5a7d11"


@pytest.fixture
def lines() -> Iterator[io.StringIO]:
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logs.JsonFormatter("api"))
    log = logging.getLogger("api.test")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    yield out
    log.removeHandler(handler)
    logs.bind_run_id(None)


def entries(out: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_a_record_is_one_json_line_with_the_fixed_fields(lines: io.StringIO) -> None:
    logs.bind_run_id(RUN)
    logging.getLogger("api.test").info("run finished", extra={"status": "succeeded"})
    (entry,) = entries(lines)
    assert entry["event"] == "run finished" and entry["status"] == "succeeded"
    assert entry["service"] == "api" and entry["run_id"] == RUN
    assert entry["severity"] == "INFO" and str(entry["time"]).endswith("Z")


def test_only_allowed_safe_extras_get_through(lines: io.StringIO) -> None:
    logging.getLogger("api.test").info(
        "x",
        extra={
            "status": "what is the dose for my mother Jane?",  # free text: dropped
            "mode": "agentic",
            "question": "secret question",  # not on the list: dropped
            "count": 3,
        },
    )
    (entry,) = entries(lines)
    assert entry["mode"] == "agentic" and entry["count"] == 3
    assert "status" not in entry and "question" not in entry
    assert "secret" not in lines.getvalue() and "Jane" not in lines.getvalue()


def test_exceptions_keep_only_the_type(lines: io.StringIO) -> None:
    try:
        raise ValueError("203.0.113.9 asked about metformin")
    except ValueError:
        logging.getLogger("api.test").exception("failed")
    (entry,) = entries(lines)
    assert entry["error_type"] == "ValueError"
    assert "203.0.113.9" not in lines.getvalue() and "metformin" not in lines.getvalue()


def test_third_party_records_never_copy_their_text() -> None:
    record = logging.LogRecord(
        "uvicorn.error",
        logging.WARNING,
        "f",
        1,
        "GET /x?k=SECRET from 203.0.113.9",
        (),
        None,
    )
    text = logs.JsonFormatter("ui").format(record)
    assert "SECRET" not in text and "203.0.113.9" not in text
    assert json.loads(text)["event"] == "third_party_log"


def test_run_id_binding_accepts_only_uuids_and_travels_in_a_header() -> None:
    logs.bind_run_id("not a uuid; DROP TABLE")
    assert logs.current_run_id() is None and logs.run_headers() == {}
    logs.bind_run_id(uuid.UUID(RUN))
    assert logs.run_headers() == {"X-Run-Id": RUN}
    logs.bind_run_id(None)


@pytest.mark.asyncio
async def test_the_middleware_binds_the_header_for_the_request() -> None:
    seen: list[str | None] = []

    async def app(scope: object, receive: object, send: object) -> None:
        seen.append(logs.current_run_id())

    middleware = logs.RunIdMiddleware(app)
    scope = {"type": "http", "headers": [(b"x-run-id", RUN.encode())]}
    await middleware(scope, None, None)
    await middleware({"type": "http", "headers": []}, None, None)
    assert seen == [RUN, None]


def test_cloud_mode_installs_json_and_silences_access_logs() -> None:
    logs.configure_logging("agent", cloud=True)
    root = logging.getLogger()
    assert isinstance(root.handlers[0].formatter, logs.JsonFormatter)
    assert logging.getLogger("uvicorn.access").level == logging.CRITICAL
    logs.configure_logging("agent", cloud=False)
    assert not isinstance(root.handlers[0].formatter, logs.JsonFormatter)
