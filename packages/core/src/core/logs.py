"""Structured logs that cannot carry what must never be logged (ADR 0019).

In cloud mode every record is one JSON line with a fixed set of fields: time, severity, service,
logger, event and, when one is bound, the run id. Messages of our own code are fixed words; extra
fields pass only if their name is on ALLOWED_FIELDS and their value is a number, boolean or a short
token-like string. Records of third-party libraries (uvicorn, httpx, gradio) keep only the logger
name and level: their text can hold URLs, addresses or input, so it is never copied. Exceptions
keep their type name, never the message or a traceback, which can quote data.

The run id travels in a context variable. The API sends it to the agent and the agent to the MCP
service in the X-Run-Id header, and each service binds it for its request.
"""

import contextvars
import json
import logging
import re
import sys
import time
import uuid
from typing import Any

RUN_ID_HEADER = "X-Run-Id"
OWN_LOGGERS = ("api", "ui", "lifesci_agent", "lifesci_mcp", "core", "retrieval")
ALLOWED_FIELDS = frozenset(
    {
        "status",
        "mode",
        "code",
        "outcome",
        "tool",
        "latency_ms",
        "count",
        "turns",
        "cost_usd",
        "pool",
        "refund",
        "deleted",
    }
)
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

_run_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "run_id", default=None
)


def bind_run_id(value: str | uuid.UUID | None) -> contextvars.Token[str | None]:
    """Bind the run id for this request, or clear it. Anything that is not a UUID is ignored."""
    text = None
    if value is not None:
        try:
            text = str(uuid.UUID(str(value)))
        except ValueError:
            text = None
    return _run_id.set(text)


def current_run_id() -> str | None:
    return _run_id.get()


def run_headers() -> dict[str, str]:
    """Headers that carry the bound run id to the next service, or none."""
    value = _run_id.get()
    return {RUN_ID_HEADER: value} if value else {}


def _safe(value: object) -> object | None:
    if isinstance(value, bool | int | float):
        return value
    if isinstance(value, str) and _SAFE_VALUE.match(value):
        return value
    return None


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        own = record.name.split(".")[0] in OWN_LOGGERS
        entry: dict[str, Any] = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "severity": record.levelname,
            "service": self.service,
            "logger": record.name,
        }
        run_id = _run_id.get()
        if run_id:
            entry["run_id"] = run_id
        if own:
            entry["event"] = record.getMessage()
            for name in ALLOWED_FIELDS:
                value = _safe(getattr(record, name, None))
                if value is not None:
                    entry[name] = value
        else:
            entry["event"] = "third_party_log"
        if record.exc_info and record.exc_info[0] is not None:
            entry["error_type"] = record.exc_info[0].__name__
        return json.dumps(entry, separators=(",", ":"))


def configure_logging(service: str, *, cloud: bool, level: int = logging.INFO) -> None:
    """JSON lines on stdout in cloud mode (the default text format locally).

    Cloud mode also silences uvicorn's access log (it holds client addresses and URLs) and httpx's
    request log."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    if cloud:
        handler.setFormatter(JsonFormatter(service))
    else:
        handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    for name in OWN_LOGGERS:
        logging.getLogger(name).setLevel(level)
    if cloud:
        for noisy in ("uvicorn.access", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.CRITICAL)
            logging.getLogger(noisy).propagate = False


class RunIdMiddleware:
    """Pure ASGI middleware: bind the X-Run-Id header of an incoming request for its logs."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            wanted = RUN_ID_HEADER.lower().encode("latin-1")
            value = next(
                (v.decode("latin-1") for k, v in scope["headers"] if k == wanted), None
            )
            bind_run_id(value)
        await self.app(scope, receive, send)
