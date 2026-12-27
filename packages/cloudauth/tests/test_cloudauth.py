import asyncio

import httpx
import pytest
from cloudauth import (
    AccessTokenSource,
    IdTokenAuth,
    IdTokenSource,
    TokenUnavailableError,
    id_token_auth,
    metadata_base,
    on_cloud_run,
)

JWT = "aaa.bbb.ccc"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def fetcher(responses: list[httpx.Response], calls: list[tuple[str, dict[str, str]]]):  # type: ignore[no-untyped-def]
    def fetch(url: str, params):  # type: ignore[no-untyped-def]
        calls.append((url, dict(params)))
        return responses.pop(0)

    return fetch


def reply(status: int, text: str = "", json: object = None) -> httpx.Response:
    request = httpx.Request("GET", "http://metadata")
    if json is not None:
        return httpx.Response(status, json=json, request=request)
    return httpx.Response(status, text=text, request=request)


def test_id_token_is_requested_for_the_audience_and_cached() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    clock = Clock()
    source = IdTokenSource(
        "https://api-x.run.app",
        fetch=fetcher([reply(200, JWT), reply(200, "ddd.eee.fff")], calls),
        clock=clock,
    )
    assert source.token() == JWT
    assert source.token() == JWT  # cached
    assert len(calls) == 1
    assert calls[0][1]["audience"] == "https://api-x.run.app"
    assert calls[0][0].endswith("/service-accounts/default/identity")
    clock.now = 3000.0  # inside the refresh margin of the 3000 s lifetime
    assert source.token() == "ddd.eee.fff"


def test_id_token_failure_hides_detail() -> None:
    source = IdTokenSource(
        "https://api-x.run.app", fetch=fetcher([reply(500, "secret detail")], [])
    )
    with pytest.raises(TokenUnavailableError) as info:
        source.token()
    assert "secret" not in str(info.value)


def test_id_token_rejects_a_non_token_body() -> None:
    source = IdTokenSource(
        "https://api-x.run.app", fetch=fetcher([reply(200, "oops")], [])
    )
    with pytest.raises(TokenUnavailableError):
        source.token()


def test_audience_is_https_and_an_odd_one_is_refused() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    source = IdTokenSource("http://api:8000", fetch=fetcher([reply(200, JWT)], calls))
    source.token()
    assert calls[0][1]["audience"] == "https://api:8000"  # asked for in its https form
    with pytest.raises(ValueError):
        IdTokenSource("ftp://api")
    with pytest.raises(ValueError):
        IdTokenSource("api")


def test_access_token_uses_expires_in() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    clock = Clock()
    ok = {"access_token": "tok1", "expires_in": 3599}
    source = AccessTokenSource(
        fetch=fetcher(
            [reply(200, json=ok), reply(200, json={**ok, "access_token": "tok2"})],
            calls,
        ),
        clock=clock,
    )
    assert source.token() == "tok1"
    clock.now = 3000.0
    assert source.token() == "tok1"
    clock.now = 3600.0 - 30
    assert source.token() == "tok2"
    assert calls[0][0].endswith("/service-accounts/default/token")


@pytest.mark.parametrize(
    "body", [{}, {"access_token": "", "expires_in": 5}, {"access_token": "x"}]
)
def test_access_token_bad_body(body: dict[str, object]) -> None:
    source = AccessTokenSource(fetch=fetcher([reply(200, json=body)], []))
    with pytest.raises(TokenUnavailableError):
        source.token()


def test_access_token_async() -> None:
    source = AccessTokenSource(
        fetch=fetcher([reply(200, json={"access_token": "t", "expires_in": 100})], [])
    )
    assert asyncio.run(source.async_token()) == "t"


def test_auth_adds_the_bearer_header_sync_and_async() -> None:
    source = IdTokenSource(
        "https://api-x.run.app", fetch=fetcher([reply(200, JWT)] * 1, [])
    )
    auth = IdTokenAuth(source)
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(handler), auth=auth) as client:
        client.get("https://api-x.run.app/healthz")

    async def go() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), auth=auth
        ) as c:
            await c.get("https://api-x.run.app/healthz")

    asyncio.run(go())
    assert seen == [f"Bearer {JWT}", f"Bearer {JWT}"]


def test_id_token_auth_only_on_cloud_run() -> None:
    assert id_token_auth("https://x.run.app", {}) is None
    assert isinstance(
        id_token_auth("https://x.run.app", {"K_SERVICE": "ui"}), IdTokenAuth
    )
    assert on_cloud_run({"K_SERVICE": "ui"}) and not on_cloud_run({})


def test_metadata_host_can_be_overridden_for_tests() -> None:
    assert metadata_base({"GCE_METADATA_HOST": "fake:8080"}).startswith(
        "http://fake:8080/"
    )
    assert "metadata.google.internal" in metadata_base({})
