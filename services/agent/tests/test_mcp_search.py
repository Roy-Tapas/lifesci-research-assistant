"""Tests for baseline retrieval through MCP (backlog 28). No network, database or paid calls."""

import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from core.baseline import BaselineFlag
from core.tools import Passage
from fastapi.testclient import TestClient
from lifesci_agent import server
from lifesci_agent.agent_settings import AgentSettings
from lifesci_agent.baseline_events import build_draft_fn, run_baseline
from lifesci_agent.mcp_search import McpSearch, RetrievalUnavailableError
from pydantic import SecretStr

URL = "http://mcp:8001/mcp"
TOKEN = "test-token"
SETTINGS = AgentSettings(
    anthropic_api_key=SecretStr("k"), model="m", mcp_token=SecretStr(TOKEN)
)
WEIGHT = "Body weight fell by 14.9% with semaglutide and by 2.4% with placebo over the whole trial."
QUOTE = "Body weight fell by 14.9% with semaglutide and by 2.4% with placebo"


def passage(pid: int, text: str = WEIGHT, score: float = 0.5) -> dict[str, Any]:
    return {
        "passage_id": pid,
        "document_id": f"PMC{pid}",
        "title": "T",
        "section": "results",
        "year": 2023,
        "text": text,
        "score": score,
    }


def tool_result(passages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [{"type": "text", "text": "ignored"}],
            "structuredContent": {
                "passages": passages,
                "usage": {"est_cost_usd": "0.0001"},
            },
            "isError": False,
        },
    }


def search_with(handler: Any) -> tuple[McpSearch, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[no-any-return]

    return McpSearch(URL, TOKEN, transport=httpx.MockTransport(wrapped)), seen


def test_search_calls_the_search_tool_with_the_token_and_keeps_the_order() -> None:
    ranked = [passage(9, score=0.9), passage(2, score=0.8), passage(5, score=0.1)]
    search, seen = search_with(lambda r: httpx.Response(200, json=tool_result(ranked)))
    got = search("What changed?", 10)
    assert [p.passage_id for p in got] == [9, 2, 5]
    assert all(isinstance(p, Passage) for p in got)
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == URL and request.headers["X-MCP-Token"] == TOKEN
    body = json.loads(request.content)
    assert body["method"] == "tools/call"
    assert body["params"] == {
        "name": "search_literature",
        "arguments": {"query": "What changed?", "top_k": 10},
    }


def test_text_block_fallback_when_there_is_no_structured_content() -> None:
    payload = tool_result([passage(1)])
    result = payload["result"]
    result["content"] = [
        {"type": "text", "text": json.dumps(result.pop("structuredContent"))}
    ]
    search, _ = search_with(lambda r: httpx.Response(200, json=payload))
    assert [p.passage_id for p in search("Q?", 10)] == [1]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"detail": "bad token with secret words"}),
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -1}}),
        httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"isError": True, "content": []},
            },
        ),
        httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}),
        httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"structuredContent": {"passages": [{"passage_id": "x"}]}},
            },
        ),
    ],
)
def test_an_unusable_reply_is_a_retrieval_error_without_leaking_details(
    response: httpx.Response,
) -> None:
    search, _ = search_with(lambda r: response)
    with pytest.raises(RetrievalUnavailableError) as info:
        search("Q?", 10)
    assert "secret words" not in str(info.value) and TOKEN not in str(info.value)


def test_a_connection_failure_is_a_retrieval_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    search, _ = search_with(refuse)
    with pytest.raises(RetrievalUnavailableError, match="unreachable"):
        search("Q?", 10)


# --- baseline retrieves only through MCP ---------------------------------------------------------


def fake_claude(passage_id: int) -> tuple[Any, list[dict[str, Any]]]:
    """A client whose one reply cites passage_id with a valid quote."""
    calls: list[dict[str, Any]] = []
    body = {
        "answer": f"Weight fell by 14.9% [P{passage_id}].",
        "citations": [{"passage_id": passage_id, "quote": QUOTE}],
        "limitations": [],
    }

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(body))],
            usage=SimpleNamespace(
                input_tokens=100,
                output_tokens=20,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
        )

    return SimpleNamespace(messages=SimpleNamespace(create=create)), calls


def test_baseline_reaches_the_corpus_only_through_one_mcp_call() -> None:
    search, seen = search_with(
        lambda r: httpx.Response(200, json=tool_result([passage(7)]))
    )
    client, claude_calls = fake_claude(7)
    drafted = build_draft_fn(search, client)("Q?")  # type: ignore[arg-type]
    assert [p.passage_id for p in drafted.passages] == [7]
    assert drafted.draft is not None and drafted.failure is None
    # the only HTTP request the baseline made was the MCP tools/call
    assert [(r.method, str(r.url)) for r in seen] == [("POST", URL)]
    assert len(claude_calls) == 1
    assert "PMC7" in json.dumps(claude_calls[0]["messages"]) or "P7" in json.dumps(
        claude_calls[0]["messages"]
    )


def test_an_mcp_failure_gives_a_clear_system_error_event() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    search, _ = search_with(refuse)
    client, claude_calls = fake_claude(7)

    async def collect() -> list[Any]:
        return [
            e
            async for e in run_baseline("Q?", build_draft_fn(search, client))  # type: ignore[arg-type]
        ]

    events = asyncio.run(collect())
    assert len(events) == 1
    event = events[0]
    assert event.type == "error"
    assert event.reason == "baseline failed: retrieval_unavailable"
    assert claude_calls == []  # Claude is never called without evidence


def test_the_run_endpoint_streams_the_error_for_an_mcp_failure() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    search, _ = search_with(refuse)
    client, _ = fake_claude(7)
    app = server.create_app(
        SETTINGS,
        draft_fn=build_draft_fn(search, client),  # type: ignore[arg-type]
    )
    response = TestClient(app).post(
        "/runs", json={"question": "Q?", "mode": "baseline"}
    )
    lines = [json.loads(x) for x in response.text.splitlines()]
    assert [x["type"] for x in lines] == ["error"]
    assert lines[0]["reason"] == "baseline failed: retrieval_unavailable"
    assert "503" not in response.text and TOKEN not in response.text


def test_no_passages_from_mcp_is_still_an_abstention_not_an_error() -> None:
    search, _ = search_with(lambda r: httpx.Response(200, json=tool_result([])))
    client, claude_calls = fake_claude(7)
    drafted = build_draft_fn(search, client)("Q?")  # type: ignore[arg-type]
    assert drafted.failure is BaselineFlag.NO_PASSAGES and claude_calls == []


def test_the_search_cost_is_carried_into_the_baseline_result_cost() -> None:
    # tool_result reports an embedding cost of 0.0001; the run's cost is Claude's plus that.
    search, _ = search_with(
        lambda r: httpx.Response(200, json=tool_result([passage(7)]))
    )
    assert search("Q?", 5).est_cost_usd == Decimal("0.0001")
    client, _ = fake_claude(7)
    drafted = build_draft_fn(search, client)("Q?")  # type: ignore[arg-type]
    assert drafted.retrieval_cost_usd == Decimal("0.0001")

    async def collect() -> list[Any]:
        return [e async for e in run_baseline("Q?", build_draft_fn(search, client))]  # type: ignore[arg-type]

    events = asyncio.run(collect())
    result = next(e for e in events if e.type == "result")
    claude_only = float(drafted.usage.est_cost_usd)
    assert result.cost_usd == pytest.approx(claude_only + 0.0001)


def test_the_search_cost_is_kept_when_no_passages_come_back() -> None:
    body = tool_result([])
    search, _ = search_with(lambda r: httpx.Response(200, json=body))
    client, calls = fake_claude(7)
    drafted = build_draft_fn(search, client)("Q?")  # type: ignore[arg-type]
    assert drafted.failure is BaselineFlag.NO_PASSAGES and calls == []
    assert drafted.retrieval_cost_usd == Decimal("0.0001")
