"""A query string on the page address (?utm_source=..., ?fbclid=... from a shared link) must not
break the page. With Gradio's `root` emptied (ADR 0024) its client builds request addresses from the
whole page address, so "/?utm_source=x" became "/?utm_source=x/gradio_api/queue/join" (405) and every
panel showed an error. A page script cannot fix it (Gradio starts its first requests before it runs
the `head` scripts), so such a request is redirected to "/". A browser keeps the fragment.

The real-browser check (query string, fragment kept, no failing request) is in
scripts/ui_browser_check.py."""

from collections.abc import MutableMapping
from typing import Any

import pytest
from test_web import make


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize(
    "query", ["?utm_source=linkedin", "?fbclid=abc&x=1", "?__theme=dark", "?a"]
)
def test_a_page_request_with_a_query_string_goes_to_the_plain_address(
    local: bool, query: str
) -> None:
    client, _, _ = make(local)
    response = client.get("/" + query, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert response.headers["cache-control"] == "no-store"
    assert response.content == b""  # nothing of the page, and no query reflected back


def test_the_plain_address_still_serves_the_page() -> None:
    client, _, _ = make(True)
    assert client.get("/").status_code == 200
    followed = client.get("/?utm_source=x")  # a client that follows the redirect
    assert followed.status_code == 200 and str(followed.url).endswith("/")


@pytest.mark.parametrize(
    ("method", "path", "query", "redirected"),
    [
        ("GET", "/", b"utm_source=x", True),
        ("HEAD", "/", b"utm_source=x", True),
        ("GET", "/", b"", False),
        ("POST", "/", b"x=1", False),
        ("GET", "/healthz", b"probe=1", False),
        ("GET", "/gradio_api/queue/data", b"session_hash=abc", False),
        ("POST", "/gradio_api/queue/join", b"", False),
        ("GET", "/config", b"x=1", False),
        ("GET", "/ui/state", b"x=1", False),
    ],
)
def test_only_the_page_is_redirected_not_gradios_own_requests_or_posts(
    method: str, path: str, query: bytes, redirected: bool
) -> None:
    import asyncio

    from ui.web import StripQueryMiddleware

    reached: list[str] = []
    sent: list[MutableMapping[str, Any]] = []

    async def inner(scope: object, receive: object, send: object) -> None:
        reached.append("inner")

    async def receive() -> dict[str, object]:
        return {"type": "http.request"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "query_string": query, "headers": []}
    asyncio.run(StripQueryMiddleware(inner)(scope, receive, send))
    assert (reached == []) is redirected
    assert bool(sent and sent[0]["status"] == 303) is redirected
    # other protocols (websocket, lifespan) always pass through
    asyncio.run(StripQueryMiddleware(inner)({"type": "lifespan"}, receive, send))
    assert reached[-1] == "inner"
