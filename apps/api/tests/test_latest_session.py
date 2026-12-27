"""GET /v1/sessions/latest: the caller's most recent session, so a reloaded page can show the
answer to a question it lost track of. Own data only; a session gone quiet is not returned."""

import json
from uuid import UUID

import pytest

from .conftest import Env, ask, stream

pytestmark = pytest.mark.asyncio


async def test_the_latest_session_holds_the_question_and_its_released_answer(
    env: Env,
) -> None:
    client = env.client("alice")
    session_id, run_id = await ask(client)
    await stream(client, run_id)  # the run finishes, the page never saw it
    response = await client.get("/v1/sessions/latest")
    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == session_id
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant"]
    assert body["messages"][1]["result"]["status"] == "succeeded"
    assert body["messages"][1]["result"]["answer"]


async def test_a_question_with_no_answer_yet_is_returned_alone(env: Env) -> None:
    client = env.client("alice")
    session_id, _run_id = await ask(client)  # accepted, never streamed
    body = (await client.get("/v1/sessions/latest")).json()
    assert body["session_id"] == session_id
    assert [m["role"] for m in body["messages"]] == ["user"]


async def test_the_newest_session_wins(env: Env) -> None:
    client = env.client("alice")
    await ask(client, key="key-00001")
    second, _ = await ask(client, key="key-00002")
    assert (await client.get("/v1/sessions/latest")).json()["session_id"] == second


async def test_a_visitor_never_gets_someone_elses_session(env: Env) -> None:
    await ask(env.client("alice"))
    nothing = await env.client("bob").get("/v1/sessions/latest")
    assert nothing.status_code == 404
    assert nothing.json() == {"detail": {"code": "not_found"}}
    # asking for nothing is not an ownership attack: it is not audited as one
    assert await env.sql("SELECT 1 FROM app.audit WHERE event_type = 'ownership_denied'") == []


async def test_a_session_gone_quiet_is_not_returned(env: Env) -> None:
    client = env.client("alice")
    await ask(client)
    await env.sql(
        "UPDATE app.messages SET created_at = now() - interval '3 hours'"
    )
    assert (await client.get("/v1/sessions/latest")).status_code == 404


async def test_latest_needs_an_identity_and_does_not_shadow_a_session_id(
    env: Env,
) -> None:
    assert (await env.client(None).get("/v1/sessions/latest")).status_code == 401
    client = env.client("alice")
    session_id, _ = await ask(client)
    by_id = await client.get(f"/v1/sessions/{session_id}")
    assert by_id.status_code == 200 and by_id.json()["session_id"] == session_id
    assert json.loads(by_id.text)["messages"][0]["role"] == "user"
    assert UUID(session_id)
