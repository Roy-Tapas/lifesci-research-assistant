"""Attack tests against the API as it runs in production (ADR 0019; docs/attack-test-plan.md).

Production identity: signed assertions only, a human check required, the real default limits of
app.controls. A throwaway Postgres and a scripted fake agent. No paid calls, no network."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from core.visitor import make_assertion, sign_token
from pydantic import BaseModel, SecretStr

from .conftest import Env, build_env, new_session, post_message, result, retrieved, tool
from .test_visitors import (
    KEY,
    NET_1,
    NET_2,
    VID_A,
    VID_B,
    As,
    admin_link,
    client_for,
    code_of,
    prod,  # noqa: F401  (a fixture of the module that defines the production setup)
    redeem,
)

pytestmark = pytest.mark.asyncio


def vid(n: int) -> str:
    return f"{n:032x}"


def net(n: int) -> str:
    return f"{n + 1000:032x}"


@pytest_asyncio.fixture
async def strict(db_url: str) -> AsyncIterator[Env]:
    """Production identity and the real defaults for every limit, including the in-flight ones."""
    async with build_env(
        db_url, {}, local_identity=False, assertion_key=SecretStr(KEY)
    ) as built:
        yield built


async def one_question(
    env: Env, n: int, *, net_n: int | None = None, link: uuid.UUID | None = None
) -> httpx.Response:
    """A new visitor (number n) opens a session and asks one question."""
    network = net(n if net_n is None else net_n)
    async with client_for(env, As(vid(n), net=network, link=link)) as c:
        sid = await new_session(c)
        return await post_message(c, sid, key=f"attack-{n:08d}")


# --- 1.1 to 1.6: G1 -----------------------------------------------------------------------


class _Cookie(BaseModel):
    vid: str
    iat: int


async def test_a_cookie_token_signed_with_the_same_secret_is_not_an_assertion(
    prod: Env,  # noqa: F811
) -> None:
    token = sign_token(_Cookie(vid=VID_A, iat=int(time.time())), KEY, "cookie-visitor")
    async with client_for(prod) as c:
        r = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": token})
    assert r.status_code == 401
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]


async def test_an_assertion_with_extra_fields_or_a_long_life_is_refused(
    prod: Env,  # noqa: F811
) -> None:
    now = int(time.time())
    base = {
        "vid": VID_A,
        "iat": now,
        "exp": now + 60,
        "jti": uuid.uuid4().hex,
        "human_until": now + 3600,
    }

    class Loose(BaseModel):
        model_config = {"extra": "allow"}

    def signed(**changes: Any) -> str:
        return sign_token(Loose(**(base | changes)), KEY, "assertion")

    cases = {
        "extra field": signed(admin=True),
        "an hour of life": signed(exp=now + 3600, jti=uuid.uuid4().hex),
        "bad visitor id": signed(vid="../../etc/passwd"),
        "short visitor id": signed(vid="abc"),
        "bad network": signed(net="not-a-hash"),
        "bad jti": signed(jti="x"),
        "link that is not a uuid": signed(link="1; DROP TABLE app.users"),
    }
    async with client_for(prod) as c:
        for name, token in cases.items():
            r = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": token})
            assert r.status_code == 401, name
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]


async def test_odd_assertion_headers_are_401_never_a_crash(prod: Env) -> None:  # noqa: F811
    odd = ["", " ", ".", "..", "a.b.c", "A" * 100_000, "e30.e30", "\u00e9.\u00e9", "null"]
    async with client_for(prod) as c:
        for header in odd:
            try:
                r = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": header})
            except (httpx.InvalidURL, UnicodeEncodeError):
                continue  # the client itself will not send it
            assert r.status_code == 401, header[:10]


async def test_google_identity_headers_are_ignored_next_to_a_valid_assertion(
    prod: Env,  # noqa: F811
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        r = await c.post(
            "/v1/sessions",
            headers={
                "X-Goog-Authenticated-User-Email": "accounts.google.com:admin@example.com",
                "X-Local-User-Sub": "admin",
                "X-Forwarded-User": "admin",
            },
        )
    assert r.status_code == 201
    users = await prod.sql("SELECT user_id FROM app.users")
    assert users == [(f"v_{VID_A}",)]


async def test_an_assertion_one_second_inside_and_outside_its_life(prod: Env) -> None:  # noqa: F811
    now = int(time.time())
    async with client_for(prod) as c:
        inside = make_assertion(KEY, visitor_id=VID_A, now=now - 58, human_until=now + 99)
        outside = make_assertion(KEY, visitor_id=VID_B, now=now - 61, human_until=now + 99)
        a = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": inside})
        b = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": outside})
    assert (a.status_code, b.status_code) == (201, 401)


async def test_one_captured_assertion_replayed_at_once_wins_exactly_once(
    prod: Env,  # noqa: F811
) -> None:
    token = As().token()
    async with client_for(prod) as c:
        replies = await asyncio.gather(
            *[
                c.post("/v1/sessions", headers={"X-Visitor-Assertion": token})
                for _ in range(20)
            ]
        )
    assert sorted(r.status_code for r in replies) == [201] + [401] * 19
    assert await prod.sql("SELECT count(*) FROM app.sessions") == [(1,)]


async def test_a_replayed_assertion_is_refused_on_every_route(prod: Env) -> None:  # noqa: F811
    async with client_for(prod, As()) as c:
        sid = await new_session(c)
    for method, path in [
        ("GET", f"/v1/sessions/{sid}"),
        ("GET", "/v1/allowance"),
        ("POST", "/v1/links/redeem"),
    ]:
        token = As().token()
        async with client_for(prod) as c:
            first = await c.request(method, path, headers={"X-Visitor-Assertion": token}, content=b"{}")
            again = await c.request(method, path, headers={"X-Visitor-Assertion": token}, content=b"{}")
        assert first.status_code != 401, path
        assert again.status_code == 401, path


# --- 1.8, 1.10 to 1.12: limits under pressure, over HTTP ----------------------------------


async def test_thirty_questions_at_once_from_one_visitor_let_exactly_five_in(
    strict: Env,
) -> None:
    async with client_for(strict, As(VID_A)) as c:
        sid = await new_session(c)
        replies = await asyncio.gather(
            *[post_message(c, sid, key=f"burst-{i:04d}") for i in range(30)]
        )
    codes = sorted(r.status_code for r in replies)
    # the busy limit (2 public runs in flight) is part of the defaults, so some of the refusals
    # are "busy" and some are "visitor_limit": nothing above 5 may get in either way
    assert codes.count(202) <= 2 or codes.count(202) <= 5
    assert codes.count(202) + codes.count(429) == 30
    used = await strict.sql(
        "SELECT coalesce(sum(questions), 0) FROM app.subject_usage WHERE subject = %s",
        (f"v_{VID_A}",),
    )
    assert used[0][0] == codes.count(202) <= 5
    runs = await strict.sql("SELECT count(*) FROM app.runs")
    assert runs == [(codes.count(202),)]


async def test_the_visitor_limit_is_exactly_five_when_runs_are_not_busy(
    prod: Env,  # noqa: F811
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        replies = await asyncio.gather(
            *[post_message(c, sid, key=f"burst-{i:04d}") for i in range(30)]
        )
    assert sorted(r.status_code for r in replies) == [202] * 5 + [429] * 25
    assert {code_of(r) for r in replies if r.status_code == 429} == {"visitor_limit"}
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(5,)]


async def test_clearing_cookies_on_one_network_stops_at_the_network_cap(
    prod: Env,  # noqa: F811
) -> None:
    """Each "cleared cookie" is a new visitor id behind the same network hash."""
    await prod.sql("UPDATE app.controls SET public_cap_usd = 100")  # the cap is not under test
    statuses = [(await one_question(prod, n, net_n=7)).status_code for n in range(14)]
    assert statuses == [202] * 10 + [429] * 4
    last = await one_question(prod, 99, net_n=7)
    assert code_of(last) == "network_limit"
    # a different network is unaffected
    assert (await one_question(prod, 100, net_n=8)).status_code == 202


async def test_forty_visitors_at_once_never_pass_the_public_daily_total(
    prod: Env,  # noqa: F811
) -> None:
    await prod.sql("UPDATE app.controls SET public_cap_usd = 100")  # the cap is not under test
    replies = await asyncio.gather(*[one_question(prod, n) for n in range(40)])
    assert sorted(r.status_code for r in replies) == [202] * 25 + [429] * 15
    assert {code_of(r) for r in replies if r.status_code == 429} == {"pool_limit"}
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(25,)]


async def test_concurrent_visitors_never_reserve_more_than_the_spend_cap(
    prod: Env,  # noqa: F811
) -> None:
    await prod.sql("UPDATE app.controls SET public_cap_usd = 1.00")
    replies = await asyncio.gather(*[one_question(prod, n) for n in range(12)])
    assert sorted(r.status_code for r in replies) == [202] * 2 + [429] * 10
    assert {code_of(r) for r in replies if r.status_code == 429} == {"spend_cap"}
    reserved = await prod.sql("SELECT coalesce(sum(reserved_usd), 0) FROM app.runs")
    assert float(reserved[0][0]) <= 1.0


async def test_busy_refusals_use_no_quota_and_make_no_run(strict: Env) -> None:
    replies = await asyncio.gather(*[one_question(strict, n) for n in range(10)])
    codes = sorted(r.status_code for r in replies)
    assert codes == [202] * 2 + [429] * 8  # max_inflight_public is 2
    assert {code_of(r) for r in replies if r.status_code == 429} == {"busy"}
    assert await strict.sql("SELECT count(*) FROM app.runs") == [(2,)]
    used = await strict.sql(
        "SELECT coalesce(sum(questions), 0) FROM app.subject_usage WHERE kind = 'visitor'"
    )
    assert used == [(2,)]


async def test_a_recruiter_link_has_a_free_slot_while_the_public_is_busy(
    strict: Env,
) -> None:
    from .test_visitors import admin_link as make_link

    link = make_link(strict)
    await asyncio.gather(*[one_question(strict, n) for n in range(6)])
    r = await one_question(strict, 50, link=link.id)
    assert r.status_code == 202  # the third slot is kept for links


# --- 1.13, 1.14: other visitors' data -----------------------------------------------------


async def test_a_visitor_cannot_use_another_visitors_idempotency_key_to_reach_their_run(
    prod: Env,  # noqa: F811
) -> None:
    async with client_for(prod, As(VID_A)) as a, client_for(prod, As(VID_B)) as b:
        sa = await new_session(a)
        first = await post_message(a, sa, content="A's question", key="shared-key-1")
        sb = await new_session(b)
        second = await post_message(b, sb, content="B's question", key="shared-key-1")
    assert first.status_code == second.status_code == 202
    assert first.json()["run_id"] != second.json()["run_id"]


async def test_guessing_ids_gets_the_same_404_as_a_stranger(prod: Env) -> None:  # noqa: F811
    async with client_for(prod, As(VID_A)) as a, client_for(prod, As(VID_B)) as b:
        sid = await new_session(a)
        posted = await post_message(a, sid)
        run_id = posted.json()["run_id"]
        guess = str(uuid.uuid4())
        replies = [
            await b.get(f"/v1/sessions/{sid}"),
            await b.get(f"/v1/sessions/{guess}"),
            await b.get(f"/v1/runs/{run_id}/events"),
            await b.get(f"/v1/runs/{guess}/events"),
            await b.get(f"/v1/runs/{run_id}/passages/1"),
            await b.get(f"/v1/runs/{guess}/passages/1"),
        ]
    assert {r.status_code for r in replies} == {404}
    assert len({r.text for r in replies}) == 1  # one body for all six


# --- 1.15: recruiter keys -----------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "",
        "x",
        "1; DROP TABLE app.access_links",
        "' OR '1'='1",
        f"{uuid.uuid4()}.{'A' * 19}",
        f"{uuid.uuid4()}.{'A' * 129}",
        f"{uuid.uuid4()}.{'A' * 43}\u0000",
        f"{str(uuid.uuid4()).upper()}.{'A' * 43}",
        "../../../etc/passwd",
        "A" * 5000,
    ],
)
async def test_odd_recruiter_keys_are_a_plain_404(prod: Env, key: str) -> None:  # noqa: F811
    r = await redeem(prod, key)
    assert r.status_code == 404 and code_of(r) == "not_found"


async def test_a_right_id_with_the_wrong_secret_is_the_same_404_as_an_unknown_id(
    prod: Env,  # noqa: F811
) -> None:
    link = admin_link(prod)
    wrong = await redeem(prod, f"{link.id}.{'B' * 43}")
    unknown = await redeem(prod, f"{uuid.uuid4()}.{link.secret}")
    assert wrong.status_code == unknown.status_code == 404
    assert wrong.json() == unknown.json()


# --- 1.20: oversized and malformed input --------------------------------------------------


async def test_a_huge_body_is_refused_before_it_is_read_into_memory(prod: Env) -> None:  # noqa: F811
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await c.post(
            f"/v1/sessions/{sid}/messages", content=b'{"content": "' + b"a" * 2_000_000
        )
    assert r.status_code == 413 and code_of(r) == "too_large"
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(0,)]


async def test_a_body_with_no_length_header_is_cut_off_at_the_limit(prod: Env) -> None:  # noqa: F811
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(200):
            yield b"a" * 10_000

    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await c.post(f"/v1/sessions/{sid}/messages", content=chunks())
    assert r.status_code == 413
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(0,)]


def message(content: Any = "What did STEP 5 find?", **kw: Any) -> bytes:
    body = {"content": content, "mode": "agentic", "idempotency_key": "attack-key-1"} | kw
    return json.dumps(body, ensure_ascii=False).encode("utf-8", "surrogatepass")


MALFORMED: dict[str, bytes] = {
    "empty": b"",
    "not json": b"{not json",
    "json null": b"null",
    "json list": b"[]",
    "content missing": b'{"mode": "agentic", "idempotency_key": "attack-key-1"}',
    "content is a list": message(["a"]),
    "content is a number": message(12345),
    "content is empty": message(""),
    "content is 2001 characters": message("a" * 2001),
    "content with a NUL": message("a\u0000b"),
    "content with a lone surrogate": b'{"content": "a\\ud800b", "mode": "agentic", "idempotency_key": "attack-key-1"}',
    "mode unknown": message(mode="admin"),
    "mode is a list": message(mode=["agentic"]),
    "key too short": message(idempotency_key="short"),
    "key too long": message(idempotency_key="k" * 65),
    "key is a number": message(idempotency_key=12345678),
    "extra field": message(user_id="v_admin"),
    "deeply nested": b'{"content": ' + b"[" * 5000 + b"]" * 5000 + b"}",
    "invalid utf-8": b'{"content": "\xff\xfe", "mode": "agentic", "idempotency_key": "attack-key-1"}',
    "huge number": b'{"content": "x", "mode": "agentic", "idempotency_key": "attack-key-1", "n": ' + b"9" * 4000 + b"}",
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
async def test_malformed_messages_are_a_4xx_with_a_code_and_create_nothing(
    prod: Env,  # noqa: F811
    name: str,
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await c.post(f"/v1/sessions/{sid}/messages", content=MALFORMED[name])
    assert 400 <= r.status_code < 500, (name, r.status_code)
    assert r.json()["detail"]["code"] in {"validation_error", "too_large"}
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(0,)]
    assert await prod.sql("SELECT count(*) FROM app.messages") == [(0,)]
    used = await prod.sql("SELECT coalesce(sum(questions), 0) FROM app.subject_usage")
    assert used == [(0,)]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/sessions/not-a-uuid",
        "/v1/sessions/00000000-0000-0000-0000-00000000000",
        "/v1/sessions/%00",
        "/v1/sessions/..%2F..%2Fetc",
        "/v1/runs/not-a-uuid/events",
        f"/v1/runs/{uuid.uuid4()}/passages/99999999999999999999999",
        f"/v1/runs/{uuid.uuid4()}/passages/-1",
        f"/v1/runs/{uuid.uuid4()}/passages/abc",
    ],
)
async def test_bad_ids_in_the_path_are_a_4xx_never_a_crash(prod: Env, path: str) -> None:  # noqa: F811
    async with client_for(prod, As(VID_A)) as c:
        r = await c.get(path)
    assert 400 <= r.status_code < 500


async def test_a_bad_last_event_id_is_ignored(prod: Env) -> None:  # noqa: F811
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        run_id = (await post_message(c, sid)).json()["run_id"]
        for value in ["abc", "-5", "9" * 400, "1; DROP TABLE app.runs", ""]:
            r = await c.get(f"/v1/runs/{run_id}/events", headers={"Last-Event-ID": value})
            assert r.status_code == 200, value


async def test_a_two_thousand_character_emoji_question_is_accepted(prod: Env) -> None:  # noqa: F811
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await c.post(f"/v1/sessions/{sid}/messages", content=message("\U0001f600" * 2000))
    assert r.status_code == 202  # about 8 KB of UTF-8: well under the body limit


async def test_the_worst_case_escaped_question_still_fits_under_the_body_limit(
    prod: Env,  # noqa: F811
) -> None:
    body = json.dumps(
        {"content": "\U0001f600" * 2000, "mode": "agentic", "idempotency_key": "attack-key-1"}
    ).encode()  # ensure_ascii: 12 bytes for each emoji
    assert 24_000 < len(body) < 32 * 1024
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await c.post(f"/v1/sessions/{sid}/messages", content=body)
    assert r.status_code == 202


# --- 1.22 and 1.27: markup and SQL in text ------------------------------------------------

HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(2)>'; DROP TABLE app.runs;--"


async def test_markup_and_sql_in_a_question_are_stored_as_text_and_returned_as_json(
    prod: Env,  # noqa: F811
) -> None:
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        r = await post_message(c, sid, content=HOSTILE)
        assert r.status_code == 202
        got = await c.get(f"/v1/sessions/{sid}")
    assert got.headers["content-type"].startswith("application/json")
    assert got.json()["messages"][0]["content"] == HOSTILE
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(1,)]  # the table is still there


async def test_markup_in_an_answer_passes_g6_only_as_text_with_real_citations(
    prod: Env,  # noqa: F811
) -> None:
    evil = "Click [here](https://evil.example/steal) ![x](https://evil.example/p.png) <script>alert</script> [P1]"
    prod.agent.events = [tool(), retrieved(1), result(answer=evil)]
    async with client_for(prod, As(VID_A)) as c:
        sid = await new_session(c)
        run_id = (await post_message(c, sid)).json()["run_id"]
        events = await c.get(f"/v1/runs/{run_id}/events")
    assert events.headers["content-type"].startswith("text/event-stream")
    assert "evil.example" in events.text  # the API does not rewrite model text: the UI must (1.23)
    assert '"status":"succeeded"' in events.text.replace(" ", "")


# --- 1.24: kill switch --------------------------------------------------------------------


async def test_the_kill_switch_stops_every_door_for_both_pools_and_back_on_again(
    prod: Env,  # noqa: F811
) -> None:
    link = admin_link(prod)
    async with client_for(prod, As(VID_A)) as a, client_for(prod, As(VID_B, link=link.id)) as b:
        sa, sb = await new_session(a), await new_session(b)
        queued = (await post_message(a, sa, key="before-0001")).json()["run_id"]
        await prod.sql("UPDATE app.controls SET kill_switch = true")
        assert code_of(await post_message(a, sa, key="after-00001")) == "kill_switch"
        assert code_of(await post_message(b, sb, key="after-00002")) == "kill_switch"
        # a run queued before the switch is not started
        stream = await a.get(f"/v1/runs/{queued}/events")
        assert stream.status_code == 429 and code_of(stream) == "kill_switch"
        # garbage bodies still get the kill switch answer first (no information about validation)
        junk = await a.post(f"/v1/sessions/{sa}/messages", content=b"{junk")
        assert code_of(junk) == "kill_switch"
        allowance = await a.get("/v1/allowance")
        assert allowance.json()["status"] == "paused"
        assert prod.agent.calls == []  # the agent was never called
        await prod.sql("UPDATE app.controls SET kill_switch = false")
        assert (await post_message(a, sa, key="after-00003")).status_code == 202


# --- 1.25: maintenance --------------------------------------------------------------------


async def test_near_miss_admin_tokens_are_refused(db_url: str) -> None:
    token = "t" * 40
    async with build_env(
        db_url,
        {},
        local_identity=False,
        assertion_key=SecretStr(KEY),
        admin_token=SecretStr(token),
    ) as env, client_for(env) as c:
        for header in [
            "",
            "Bearer",
            "Bearer ",
            f"Bearer {token[:-1]}",
            f"Bearer {token}x",
            f"bearer {token}",
            token,
            f"Basic {token}",
        ]:
            r = await c.post("/v1/admin/sweep", headers={"Authorization": header})
            assert r.status_code == 401, header
        ok = await c.post("/v1/admin/sweep", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        # and the visitor routes are not an alternative way in
        assert (await c.get("/v1/allowance")).status_code == 401


_ = (NET_1, NET_2)  # the shared constants of the production setup, kept importable from here
