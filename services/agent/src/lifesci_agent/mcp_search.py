"""Baseline retrieval through the MCP service's ``search_literature`` tool (backlog 28).

The agent holds no database URL and no Google credentials: the MCP service owns the read-only
database role and the embedding calls. This client posts one stateless JSON-RPC ``tools/call`` to
it, with the shared token, and returns the passages in the order the service ranked them. Text in
the passages is untrusted data and is only parsed here, never interpreted.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
from core.logs import run_headers
from core.tools import Passage, SearchLiteratureOutput
from pydantic import ValidationError

from lifesci_agent.mcp_auth import auth_headers

TOKEN_HEADER = "X-MCP-Token"
TOOL = "search_literature"
# The first call after the MCP service starts can take many seconds (Vertex client and
# credentials, ADR 0014), so the read timeout is long. The run deadline still bounds it.
DEFAULT_TIMEOUT_SECONDS = 60.0


class RetrievalUnavailableError(RuntimeError):
    """The MCP service could not return passages. The message holds no secret and no question."""


class RankedPassages(list[Passage]):
    """The passages in ranked order, plus what the search cost (the query embedding, as the MCP
    service reports it). A plain list for every other purpose."""

    est_cost_usd: Decimal = Decimal(0)


class McpSearch:
    """``search(question, k)`` over MCP: hybrid search with reranking off, no filters."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = url
        self._token = token
        self._timeout = timeout
        self._transport = transport

    def __call__(self, question: str, k: int) -> RankedPassages:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": TOOL, "arguments": {"query": question, "top_k": k}},
        }
        headers = {
            TOKEN_HEADER: self._token,
            **auth_headers(self._url),
            "Accept": "application/json, text/event-stream",
            **run_headers(),
        }
        try:
            with httpx.Client(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = client.post(self._url, json=body, headers=headers)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise RetrievalUnavailableError(
                f"retrieval service answered HTTP {exc.response.status_code}"
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            raise RetrievalUnavailableError(
                f"retrieval service unreachable or invalid: {type(exc).__name__}"
            ) from None
        return parse_passages(payload)


def parse_passages(payload: Any) -> RankedPassages:
    """The passages of a ``tools/call`` response, in order, with the search cost. Any other shape
    is an error."""
    if not isinstance(payload, dict) or "error" in payload:
        raise RetrievalUnavailableError("retrieval service returned an error")
    result = payload.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        raise RetrievalUnavailableError("retrieval tool reported an error")
    structured = result.get("structuredContent")
    if structured is None:  # older servers: the same JSON as the first text block
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                try:
                    structured = json.loads(block.get("text", ""))
                except ValueError:
                    structured = None
                break
    try:
        output = SearchLiteratureOutput.model_validate(structured)
    except ValidationError:
        raise RetrievalUnavailableError(
            "retrieval service returned an unexpected result"
        ) from None
    ranked = RankedPassages(output.passages)
    ranked.est_cost_usd = output.usage.est_cost_usd
    return ranked
