"""What a visitor sees from the API: the allowance, agentic-only outside local mode, and the
protected sweep and retention endpoints (ADR 0019). No paid calls."""

import asyncio
from collections.abc import AsyncIterator

import httpx
import psycopg
import pytest
import pytest_asyncio
from api import admin
from pydantic import SecretStr

from .conftest import Env, build_env, new_session, post_message
from .test_visitors import KEY, ROOMY, VID_A, VID_B, As, admin_link, client_for

pytestmark = pytest.mark.asyncio
TOKEN = "t" * 40


@pytest_asyncio.fixture
async def prod(db_url: str) -> AsyncIterator[Env]:
    async with build_env(
        db_url,
        ROOMY,
        local_identity=False,
        assertion_key=SecretStr(KEY),
        admin_token=SecretStr(TOKEN),
    ) as built:
        yield built


async def test_allowance_counts_a_visitors_own_questions(prod: Env) -> None:
    async with client_for(prod, As(VID_A)) as c:
        first = (await c.get("/v1/allowance")).json()
        assert (first["pool"], first["used"], first["status"]) == ("public", 0, "open")
        assert first["remaining"] == first["limit"] == 5
        sid = await new_session(c)
        assert (await post_message(c, sid)).status_code == 202
        after = (await c.get("/v1/allowance")).json()
        assert (after["used"], after["remaining"]) == (1, 4)
    async with client_for(prod, As(VID_B)) as other:  # nobody else's count
        assert (await other.get("/v1/allowance")).json()["used"] == 0


async def test_allowance_needs_a_signed_visitor_but_no_human_check(prod: Env) -> None:
    async with client_for(prod) as c:
        assert (await c.get("/v1/allowance")).status_code == 401
    async with client_for(prod, As(VID_A, human=False)) as c:
        assert (await c.get("/v1/allowance")).status_code == 200


async def test_allowance_reports_pause_and_a_link_pool(prod: Env) -> None:
    link = admin_link(prod)
    async with client_for(prod, As(VID_A, link=link.id, human=False)) as c:
        body = (await c.get("/v1/allowance")).json()
        assert (body["pool"], body["status"]) == ("links", "open")
        assert body["limit"] == 10 or body["limit"] > 0
    with psycopg.connect(prod.url) as conn:
        conn.execute("UPDATE app.controls SET kill_switch = true")
        conn.commit()
    async with client_for(prod, As(VID_A)) as c:
        assert (await c.get("/v1/allowance")).json()["status"] == "paused"


async def test_allowance_reports_a_revoked_and_an_expired_link(prod: Env) -> None:
    link = admin_link(prod)
    with psycopg.connect(prod.url) as conn:
        conn.execute(
            "UPDATE app.access_links SET expires_at = now() - interval '1 hour'"
        )
        conn.commit()
    async with client_for(prod, As(VID_A, link=link.id, human=False)) as c:
        assert (await c.get("/v1/allowance")).json()["status"] == "link_expired"
    with psycopg.connect(prod.url) as conn:
        conn.execute("UPDATE app.access_links SET revoked = true")
        conn.commit()
    async with client_for(prod, As(VID_A, link=link.id, human=False)) as c:
        assert (await c.get("/v1/allowance")).json()["status"] == "link_revoked"


async def test_the_shared_limit_shows_in_the_allowance(prod: Env) -> None:
    with psycopg.connect(prod.url) as conn:
        conn.execute("UPDATE app.controls SET public_daily_limit = 0")
        conn.commit()
    async with client_for(prod, As(VID_A)) as c:
        assert (await c.get("/v1/allowance")).json()["status"] == "shared_limit"


async def test_baseline_is_refused_outside_local_mode_and_costs_nothing(
    prod: Env,
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        response = await post_message(c, sid, mode="baseline")
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "mode_not_available"
        assert (await c.get("/v1/allowance")).json()["used"] == 0
        assert (await post_message(c, sid, key="q-0000002")).status_code == 202


async def test_baseline_stays_available_in_local_mode(env: Env) -> None:
    c = env.client()
    sid = await new_session(c)
    assert (await post_message(c, sid, mode="baseline")).status_code == 202


# --- sweep and retention ------------------------------------------------------------------


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("path", ["/v1/admin/sweep", "/v1/admin/retention"])
async def test_maintenance_needs_the_token(prod: Env, path: str) -> None:
    async with client_for(prod) as c:
        assert (await c.post(path)).status_code == 401
        assert (await c.post(path, headers=bearer("x" * 40))).status_code == 401
        assert (await c.post(path, headers={"Authorization": TOKEN})).status_code == 401
        assert (await c.post(path, headers=bearer(TOKEN))).status_code == 200
    # a visitor's own assertion is not an admin credential
    async with client_for(prod, As(VID_A)) as c:
        assert (await c.post(path)).status_code == 401


@pytest.mark.parametrize("path", ["/v1/admin/sweep", "/v1/admin/retention"])
async def test_maintenance_is_off_when_no_token_is_set(env: Env, path: str) -> None:
    async with env.client() as c:
        assert (await c.post(path, headers=bearer(TOKEN))).status_code == 404


async def test_retention_removes_old_anonymous_sessions_and_network_hashes_only(
    prod: Env,
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid_old = await new_session(c)
        assert (await post_message(c, sid_old)).status_code == 202
        sid_new = await new_session(c)
        assert (await post_message(c, sid_new, key="key-00002")).status_code == 202
    async with client_for(prod, As(VID_B)) as c:
        await new_session(c)
    with psycopg.connect(prod.url) as conn:
        conn.execute(
            "UPDATE app.sessions SET created_at = now() - interval '8 days' WHERE session_id = %s",
            (sid_old,),
        )
        conn.execute(
            "UPDATE app.runs SET created_at = now() - interval '3 days', settled_at = now()"
        )
        conn.execute(
            "INSERT INTO app.users (user_id, email) VALUES ('alice', 'alice@example.com')"
        )
        conn.execute(
            "INSERT INTO app.sessions (session_id, user_id) VALUES (gen_random_uuid(), 'alice')"
        )
        conn.execute(
            "UPDATE app.sessions SET created_at = now() - interval '30 days' WHERE user_id = 'alice'"
        )
        conn.commit()
    async with client_for(prod) as c:
        done = (await c.post("/v1/admin/retention", headers=bearer(TOKEN))).json()
    assert done["sessions_deleted"] == 1
    assert done["network_hashes_cleared"] >= 1  # the run kept in a recent session
    left = {r[0] for r in await prod.sql("SELECT session_id::text FROM app.sessions")}
    assert sid_old not in left and sid_new in left
    assert await prod.sql(
        "SELECT count(*) FROM app.sessions WHERE user_id = 'alice'"
    ) == [(1,)]
    assert await prod.sql(
        "SELECT count(*) FROM app.runs WHERE network_hash IS NOT NULL"
    ) == [(0,)]


async def test_retention_keeps_a_session_with_a_run_still_in_flight(prod: Env) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        await post_message(c, sid)
    with psycopg.connect(prod.url) as conn:
        conn.execute("UPDATE app.sessions SET created_at = now() - interval '30 days'")
        conn.execute("UPDATE app.runs SET settled_at = NULL")
        conn.commit()
    async with client_for(prod) as c:
        done = (await c.post("/v1/admin/retention", headers=bearer(TOKEN))).json()
    assert done["sessions_deleted"] == 0


async def test_the_sweep_endpoint_reports_a_result(prod: Env) -> None:
    async with client_for(prod) as c:
        response = await c.post("/v1/admin/sweep", headers=bearer(TOKEN))
    assert response.status_code == 200 and isinstance(response, httpx.Response)


async def test_the_operator_commands_run_the_sweep_and_the_retention_purge(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    for job in ("sweep", "retention"):
        lines: list[str] = []
        # in a thread: the command runs its own event loop, like a shell would
        code = await asyncio.to_thread(admin.main, [job], lines.append)
        assert code == 0 and lines[-1].startswith(f"{job}: {{")
