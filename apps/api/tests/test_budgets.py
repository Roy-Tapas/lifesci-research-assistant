"""G3 budgets (ADR 0019) against a real Postgres: a throwaway database per test, never the main
one. Two pools, counts, the busy limit, the spend reserve, settling, refunds and the sweep.
No model, agent or Google call is made."""

import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from core.contracts import Citation, ResearchResult, Run, RunStatus
from core.errors import (
    BusyError,
    IdempotencyConflictError,
    KillSwitchEngagedError,
    LeaseLostError,
    LinkExpiredError,
    LinkLimitError,
    LinkRevokedError,
    LinkUnavailableError,
    NetworkLimitError,
    PoolLimitError,
    RefusedError,
    SpendCapError,
    VisitorLimitError,
)
from core.gates import INSUFFICIENT_EVIDENCE_MESSAGE
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import HttpUrl
from retrieval import migrate as m

from .conftest import Env, ask, post_message

pytestmark = pytest.mark.asyncio
ROOMY = {"max_inflight_runs": 1000, "max_inflight_public": 1000}


async def settings(env: Env, **values: Any) -> None:
    """Change app.controls the way an operator would: a plain UPDATE, no restart."""
    names = ", ".join(f"{name} = %s" for name in values)
    await env.sql(f"UPDATE app.controls SET {names}", tuple(values.values()))


async def session_for(env: Env, user: str) -> UUID:
    await env.store.upsert(user, f"{user}@local.invalid")
    return (await env.store.create(user)).session_id


async def submit(
    env: Env,
    user: str = "alice",
    *,
    key: str | None = None,
    session: UUID | None = None,
    **kwargs: Any,
) -> Run:
    return await env.store.create_run(
        session or await session_for(env, user),
        user,
        key or f"key-{uuid.uuid4().hex[:12]}",
        "agentic",
        "What did semaglutide do?",
        **kwargs,
    )


async def make_link(
    env: Env,
    label: str = "acme",
    daily_limit: int = 10,
    expires: str = "now() + interval '14 days'",
    revoked: bool = False,
) -> UUID:
    link_id = uuid.uuid4()
    await env.sql(
        "INSERT INTO app.access_links (link_id, label, secret_sha256, daily_limit,"
        f" expires_at, revoked) VALUES (%s, %s, %s, %s, {expires}, %s)",
        (
            link_id,
            label,
            hashlib.sha256(label.encode()).hexdigest(),
            daily_limit,
            revoked,
        ),
    )
    return link_id


async def link_run(env: Env, link_id: UUID, user: str | None = None) -> Run:
    return await submit(
        env, user or f"u-{uuid.uuid4().hex[:6]}", pool="links", link_id=link_id
    )


def result_for(run_id: UUID, status: RunStatus) -> ResearchResult:
    """A valid result of each terminal status."""
    if status is RunStatus.SUCCEEDED:
        return ResearchResult(
            run_id=run_id,
            status=status,
            answer="Weight fell [P1].",
            citations=[
                Citation(
                    document_id="PMC1",
                    passage_id=1,
                    source_url=HttpUrl("https://europepmc.org/article/PMC/PMC1"),
                    section="results",
                    quote="Semaglutide produced a mean change",
                )
            ],
        )
    if status is RunStatus.ABSTAINED:
        return ResearchResult(
            run_id=run_id, status=status, answer=INSUFFICIENT_EVIDENCE_MESSAGE
        )
    return ResearchResult(run_id=run_id, status=status)


async def finish(
    env: Env,
    run: Run,
    status: RunStatus,
    cost: str = "0.10",
) -> Run:
    """Run the lifecycle the API would: screen, claim, record cost, finish."""
    await env.store.record_screen(run.run_id, True)
    claim = await env.store.claim(run.run_id)
    assert claim is not None
    await env.store.add_usage(run.run_id, claim.lease_token, 100, Decimal(cost))
    return await env.store.update_status(
        run.run_id, claim.lease_token, result_for(run.run_id, status)
    )


async def row(env: Env, query: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    rows = await env.sql(query, params)
    return rows[0] if rows else ()


async def pool_count(env: Env, pool: str) -> int:
    got = await row(
        env, "SELECT questions FROM app.pool_usage WHERE pool = %s", (pool,)
    )
    return int(got[0]) if got else 0


async def spend(env: Env, pool: str) -> tuple[Decimal, Decimal]:
    got = await row(
        env, "SELECT reserved_usd, spent_usd FROM app.spend WHERE pool = %s", (pool,)
    )
    return (got[0], got[1]) if got else (Decimal(0), Decimal(0))


async def subject_count(env: Env, kind: str, subject: str) -> int:
    got = await row(
        env,
        "SELECT questions FROM app.subject_usage WHERE kind = %s AND subject = %s",
        (kind, subject),
    )
    return int(got[0]) if got else 0


async def nothing_stored(env: Env) -> None:
    """A refused question leaves no trace in any table that counts or stores."""
    for table in (
        "app.runs",
        "app.messages",
        "app.pool_usage",
        "app.subject_usage",
        "app.spend",
    ):
        assert await env.sql(f"SELECT 1 FROM {table}") == [], table


# --- defaults and the settings row ------------------------------------------------------------


async def test_migration_defaults_match_adr_0019(budget_env: Env) -> None:
    got = await row(
        budget_env,
        "SELECT public_visitor_limit, public_network_limit, public_daily_limit, public_cap_usd,"
        " links_daily_limit, links_cap_usd, run_reserve_usd, max_inflight_runs,"
        " max_inflight_public, refund_blocked_max, retention_days FROM app.controls",
    )
    assert got == (5, 10, 25, Decimal(5), 30, Decimal(5), Decimal("0.5"), 3, 2, 2, 7)


async def test_a_visitor_gets_five_questions_then_visitor_limit(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    for _ in range(5):
        await submit(env, "alice")
    with pytest.raises(VisitorLimitError):
        await submit(env, "alice")
    assert await subject_count(env, "visitor", "alice") == 5
    await submit(env, "bob")  # another visitor is not affected


async def test_changing_a_setting_applies_to_the_next_question(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_visitor_limit=1, **ROOMY)
    await submit(env, "alice")
    with pytest.raises(VisitorLimitError):
        await submit(env, "alice")
    await settings(env, public_visitor_limit=2)  # no restart, no new store
    await submit(env, "alice")
    with pytest.raises(VisitorLimitError):
        await submit(env, "alice")
    await settings(env, public_visitor_limit=1)  # and it can go down again
    with pytest.raises(
        VisitorLimitError
    ):  # alice has asked 2, and the limit is 1 again
        await submit(env, "alice")


async def test_local_overrides_replace_the_stored_setting_only_when_given(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    env.store.limit_overrides["public_visitor_limit"] = 1
    await submit(env, "alice")
    with pytest.raises(VisitorLimitError):
        await submit(env, "alice")
    env.store.limit_overrides.clear()
    await submit(env, "alice")  # back to the stored 5


# --- every refusal has its own code ----------------------------------------------------------


async def test_each_refusal_has_its_own_error_and_code(budget_env: Env) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    network = "n" * 8

    await settings(env, public_network_limit=1)
    await submit(env, "a1", network_hash=network)
    with pytest.raises(NetworkLimitError) as network_info:
        await submit(env, "a2", network_hash=network)
    await settings(env, public_network_limit=10, public_daily_limit=1)
    with pytest.raises(PoolLimitError) as pool_info:
        await submit(env, "a3")
    await settings(env, public_daily_limit=25, public_cap_usd=Decimal("0.4"))
    with pytest.raises(SpendCapError) as cap_info:
        await submit(env, "a4")
    await settings(env, public_cap_usd=Decimal(5), kill_switch=True)
    with pytest.raises(KillSwitchEngagedError) as kill_info:
        await submit(env, "a5")
    await settings(env, kill_switch=False, max_inflight_runs=0)
    with pytest.raises(BusyError) as busy_info:
        await submit(env, "a6")
    link_info: list[RefusedError] = []
    for kwargs in (
        {"expires": "now() - interval '1 second'"},
        {"revoked": True},
        {"daily_limit": 0},
    ):
        link = await make_link(env, label=f"l{len(link_info)}", **kwargs)
        await settings(env, max_inflight_runs=1000)
        with pytest.raises(RefusedError) as info:
            await link_run(env, link)
        link_info.append(info.value)
    with pytest.raises(LinkUnavailableError) as unknown_info:
        await link_run(env, uuid.uuid4())  # no such link: foreign key not even needed

    assert [
        network_info.value.code,
        pool_info.value.code,
        cap_info.value.code,
        kill_info.value.code,
        busy_info.value.code,
        *[e.code for e in link_info],
        unknown_info.value.code,
    ] == [
        "network_limit",
        "pool_limit",
        "spend_cap",
        "kill_switch",
        "busy",
        "link_expired",
        "link_revoked",
        "link_limit",
        "link_unavailable",
    ]
    assert isinstance(link_info[0], LinkExpiredError)
    assert isinstance(link_info[1], LinkRevokedError)
    assert isinstance(link_info[2], LinkLimitError)


async def test_http_error_bodies_carry_the_refusal_code(budget_env: Env) -> None:
    env = budget_env
    client = env.client("alice")
    await settings(env, public_visitor_limit=1, **ROOMY)
    session_id, _ = await ask(client)
    over = await post_message(client, session_id, key="key-00002")
    assert (over.status_code, over.json()) == (
        429,
        {"detail": {"code": "visitor_limit"}},
    )
    await settings(env, public_visitor_limit=5, max_inflight_runs=0)
    busy = await post_message(client, session_id, key="key-00003")
    assert (busy.status_code, busy.json()) == (429, {"detail": {"code": "busy"}})
    await settings(env, max_inflight_runs=3, public_cap_usd=Decimal("0.1"))
    cap = await post_message(client, session_id, key="key-00004")
    assert (cap.status_code, cap.json()) == (429, {"detail": {"code": "spend_cap"}})


# --- the busy check: 3 slots, at most 2 public --------------------------------------------------


async def test_three_slots_with_at_most_two_public(budget_env: Env) -> None:
    env = budget_env
    link = await make_link(env)
    await submit(env, "a")
    await submit(env, "b")
    with pytest.raises(
        BusyError
    ):  # a third public question: the last slot is for links
        await submit(env, "c")
    await link_run(env, link)  # the free slot is there for a recruiter link
    with pytest.raises(BusyError):  # now all 3 are taken, for links as well
        await link_run(env, link)
    with pytest.raises(BusyError):
        await submit(env, "d")


async def test_a_finished_run_frees_its_slot(budget_env: Env) -> None:
    env = budget_env
    first = await submit(env, "a")
    await submit(env, "b")
    with pytest.raises(BusyError):
        await submit(env, "c")
    await finish(env, first, RunStatus.SUCCEEDED)
    await submit(env, "c")


async def test_busy_uses_no_question_and_stores_nothing(budget_env: Env) -> None:
    env = budget_env
    await settings(env, max_inflight_runs=0)
    for _ in range(3):
        with pytest.raises(BusyError):
            await submit(env, "alice")
    await nothing_stored(env)


# --- pools never borrow ------------------------------------------------------------------------


async def test_one_pool_filling_up_never_blocks_the_other(budget_env: Env) -> None:
    env = budget_env
    link = await make_link(env, daily_limit=100)
    await settings(env, public_daily_limit=2, links_daily_limit=2, **ROOMY)
    await submit(env, "a")
    await submit(env, "b")
    with pytest.raises(PoolLimitError):
        await submit(env, "c")
    await link_run(env, link)  # public is full, links are not
    await link_run(env, link)
    with pytest.raises(PoolLimitError):
        await link_run(env, link)
    await settings(env, public_daily_limit=5)
    await submit(env, "c")  # links being full does not block public
    assert (await pool_count(env, "public"), await pool_count(env, "links")) == (3, 2)


async def test_one_pools_spend_cap_never_blocks_the_other(budget_env: Env) -> None:
    env = budget_env
    link = await make_link(env, daily_limit=100)
    await settings(
        env,
        public_cap_usd=Decimal("1.0"),  # two reserves of $0.50
        links_cap_usd=Decimal("1.0"),
        **ROOMY,
    )
    await submit(env, "a")
    await submit(env, "b")
    with pytest.raises(SpendCapError):
        await submit(env, "c")
    await link_run(env, link)  # links have their own cap
    await link_run(env, link)
    with pytest.raises(SpendCapError):
        await link_run(env, link)
    assert await spend(env, "public") == (Decimal(1), Decimal(0))
    assert await spend(env, "links") == (Decimal(1), Decimal(0))


async def test_a_link_run_uses_the_link_and_the_links_pool_only(
    budget_env: Env,
) -> None:
    env = budget_env
    link = await make_link(env)
    run = await link_run(env, link, user="recruiter")
    assert await subject_count(env, "link", str(link)) == 1
    assert await subject_count(env, "visitor", "recruiter") == 0  # not a public visitor
    assert await pool_count(env, "links") == 1 and await pool_count(env, "public") == 0
    got = await row(
        env, "SELECT pool, link_id FROM app.runs WHERE run_id = %s", (run.run_id,)
    )
    assert got == ("links", link)


async def test_a_links_own_daily_allowance_is_its_limit(budget_env: Env) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    link = await make_link(env, daily_limit=2)
    other = await make_link(env, label="other", daily_limit=2)
    await link_run(env, link)
    await link_run(env, link)
    with pytest.raises(LinkLimitError):
        await link_run(env, link)
    await link_run(env, other)  # each link has its own allowance


# --- a refused question uses nothing ------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "refusal"),
    [
        (
            {"public_cap_usd": Decimal("0.4")},
            SpendCapError,
        ),  # fails last, after 3 counts
        ({"public_daily_limit": 0}, PoolLimitError),
        ({"public_network_limit": 0}, NetworkLimitError),
        ({"public_visitor_limit": 0}, VisitorLimitError),
        ({"kill_switch": True}, KillSwitchEngagedError),
        ({"max_inflight_runs": 0}, BusyError),
    ],
)
async def test_a_refused_question_leaves_no_trace(
    budget_env: Env, setting: dict[str, Any], refusal: type[Exception]
) -> None:
    env = budget_env
    await settings(env, **{**ROOMY, **setting})
    with pytest.raises(refusal):
        await submit(env, "alice", network_hash="net-hash-1")
    await nothing_stored(env)


async def test_a_question_refused_late_rolls_back_counts_made_earlier(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    await submit(env, "alice", network_hash="net-1")
    before = (
        await subject_count(env, "visitor", "alice"),
        await subject_count(env, "network", "net-1"),
        await pool_count(env, "public"),
        await spend(env, "public"),
    )
    await settings(
        env, public_cap_usd=Decimal("0.6")
    )  # one reserve fits, the second not
    with pytest.raises(SpendCapError):
        await submit(env, "alice", network_hash="net-1")
    after = (
        await subject_count(env, "visitor", "alice"),
        await subject_count(env, "network", "net-1"),
        await pool_count(env, "public"),
        await spend(env, "public"),
    )
    assert after == before
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 1


# --- retries --------------------------------------------------------------------------------------


async def test_a_retry_with_the_same_key_is_not_counted_twice(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_visitor_limit=1, **ROOMY)
    session = await session_for(env, "alice")
    first = await submit(env, "alice", key="same-key-1", session=session)
    again = await submit(env, "alice", key="same-key-1", session=session)
    assert again.run_id == first.run_id
    assert await subject_count(env, "visitor", "alice") == 1
    assert await pool_count(env, "public") == 1
    assert await spend(env, "public") == (Decimal("0.5"), Decimal(0))
    await settings(
        env, kill_switch=True
    )  # a retry also works while the limit is used up
    assert (
        await submit(env, "alice", key="same-key-1", session=session)
    ).run_id == first.run_id
    with pytest.raises(IdempotencyConflictError):
        await env.store.create_run(
            session, "alice", "same-key-1", "agentic", "a different question"
        )
    assert await pool_count(env, "public") == 1


# --- concurrency: 20 questions at the same moment --------------------------------------------------


async def burst(env: Env, count: int, **kwargs: Any) -> list[Run | BaseException]:
    sessions = [await session_for(env, f"v{i}") for i in range(count)]
    users = [f"v{i}" for i in range(count)]
    return list(
        await asyncio.gather(
            *[
                env.store.create_run(
                    sessions[i], users[i], f"key-{i:08d}", "agentic", "Q?", **kwargs
                )
                for i in range(count)
            ],
            return_exceptions=True,
        )
    )


def partition(results: list[Run | BaseException]) -> tuple[int, list[BaseException]]:
    refused = [r for r in results if isinstance(r, BaseException)]
    return len(results) - len(refused), refused


async def test_twenty_at_once_never_pass_the_pool_limit(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_daily_limit=7, **ROOMY)
    ok, refused = partition(await burst(env, 20))
    assert ok == 7 and len(refused) == 13
    assert all(isinstance(r, PoolLimitError) for r in refused)
    assert await pool_count(env, "public") == 7
    assert len(await env.sql("SELECT 1 FROM app.runs")) == 7
    assert len(await env.sql("SELECT 1 FROM app.messages")) == 7


async def test_twenty_at_once_never_pass_one_visitors_limit(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_visitor_limit=5, **ROOMY)
    session = await session_for(env, "alice")
    results = await asyncio.gather(
        *[
            env.store.create_run(session, "alice", f"key-{i:08d}", "agentic", "Q?")
            for i in range(20)
        ],
        return_exceptions=True,
    )
    ok, refused = partition(list(results))
    assert ok == 5 and all(isinstance(r, VisitorLimitError) for r in refused)
    assert await subject_count(env, "visitor", "alice") == 5


async def test_twenty_at_once_never_pass_a_network_limit(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_network_limit=4, **ROOMY)
    ok, refused = partition(await burst(env, 20, network_hash="shared-net"))
    assert ok == 4 and all(isinstance(r, NetworkLimitError) for r in refused)
    assert await subject_count(env, "network", "shared-net") == 4


async def test_twenty_at_once_never_pass_the_spend_cap(budget_env: Env) -> None:
    env = budget_env
    await settings(
        env, public_cap_usd=Decimal("2.0"), **ROOMY
    )  # four reserves of $0.50
    ok, refused = partition(await burst(env, 20))
    assert ok == 4 and all(isinstance(r, SpendCapError) for r in refused)
    assert await spend(env, "public") == (Decimal(2), Decimal(0))
    assert await pool_count(env, "public") == 4


async def test_twenty_at_once_never_pass_the_slots(budget_env: Env) -> None:
    env = budget_env
    ok, refused = partition(await burst(env, 20))  # 3 slots, at most 2 public
    assert ok == 2 and all(isinstance(r, BusyError) for r in refused)
    link = await make_link(env)
    mixed = await asyncio.gather(
        *[link_run(env, link, user=f"r{i}") for i in range(10)], return_exceptions=True
    )
    ok_links, refused_links = partition(list(mixed))
    assert ok_links == 1 and all(isinstance(r, BusyError) for r in refused_links)


async def test_twenty_link_questions_at_once_never_pass_the_link_limit(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    link = await make_link(env, daily_limit=6)
    results = await asyncio.gather(
        *[link_run(env, link, user=f"r{i}") for i in range(20)], return_exceptions=True
    )
    ok, refused = partition(list(results))
    assert ok == 6 and all(isinstance(r, LinkLimitError) for r in refused)
    assert await spend(env, "links") == (Decimal(3), Decimal(0))


# --- settling: the reserve becomes the real cost, exactly once --------------------------------------


async def test_finishing_replaces_the_reserve_with_the_real_cost(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    assert await spend(env, "public") == (Decimal("0.5"), Decimal(0))
    await finish(env, run, RunStatus.SUCCEEDED, cost="0.123456")
    assert await spend(env, "public") == (Decimal(0), Decimal("0.123456"))
    assert await subject_count(env, "visitor", "alice") == 1  # a good answer counts
    settled = await row(env, "SELECT settled_at, refund_kind FROM app.runs")
    assert settled[0] is not None and settled[1] is None


async def test_a_run_costing_more_than_its_reserve_keeps_the_real_cost(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await finish(env, run, RunStatus.SUCCEEDED, cost="0.55")
    assert await spend(env, "public") == (Decimal(0), Decimal("0.55"))


async def test_settling_twice_changes_nothing(budget_env: Env) -> None:
    env = budget_env
    run = await submit(env, "alice")
    claimed = await finish(env, run, RunStatus.FAILED, cost="0.20")
    state = (
        await spend(env, "public"),
        await pool_count(env, "public"),
        await subject_count(env, "visitor", "alice"),
    )
    assert await env.store.settle_run(run.run_id, "failed") is False
    assert await env.store.settle_run(run.run_id, "ok") is False
    with pytest.raises(LeaseLostError):  # a second finish does not get through either
        await env.store.update_status(
            run.run_id,
            uuid.uuid4(),
            ResearchResult(run_id=run.run_id, status=RunStatus.FAILED),
        )
    assert state == (
        await spend(env, "public"),
        await pool_count(env, "public"),
        await subject_count(env, "visitor", "alice"),
    )
    assert claimed.status is RunStatus.FAILED


async def test_concurrent_settles_of_one_run_do_the_work_once(budget_env: Env) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, True)
    claim = await env.store.claim(run.run_id)
    assert claim is not None
    await env.store.add_usage(run.run_id, claim.lease_token, 10, Decimal("0.2"))
    results = await asyncio.gather(
        *[env.store.settle_run(run.run_id, "failed") for _ in range(10)]
    )
    assert results.count(True) == 1
    assert await spend(env, "public") == (Decimal(0), Decimal("0.2"))
    assert (
        await subject_count(env, "visitor", "alice") == 0
    )  # refunded once, not ten times


async def test_a_g5_block_releases_the_reserve_and_the_question_still_counts(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, False)
    assert await spend(env, "public") == (Decimal(0), Decimal(0))
    assert await subject_count(env, "visitor", "alice") == 1
    assert await pool_count(env, "public") == 1
    await env.store.record_screen(run.run_id, False)  # a repeat changes nothing
    assert await spend(env, "public") == (Decimal(0), Decimal(0))


# --- refunds ----------------------------------------------------------------------------------------


async def test_a_system_error_is_always_refunded_but_its_cost_stays(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    session = await session_for(env, "alice")
    for i in range(
        6
    ):  # more than the refund limit for blocks: failures are not limited
        run = await submit(env, "alice", session=session, network_hash="net-1")
        await finish(env, run, RunStatus.FAILED, cost="0.10")
    assert await subject_count(env, "visitor", "alice") == 0
    assert await subject_count(env, "network", "net-1") == 0
    assert await pool_count(env, "public") == 0
    assert await spend(env, "public") == (Decimal(0), Decimal("0.6"))
    kinds = {r[0] for r in await env.sql("SELECT refund_kind FROM app.runs")}
    assert kinds == {"system_error"}


async def test_blocked_runs_are_refunded_twice_and_the_third_counts(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    session = await session_for(env, "alice")
    counts = []
    for _ in range(3):
        run = await submit(env, "alice", session=session, network_hash="net-1")
        await finish(env, run, RunStatus.BLOCKED, cost="0.10")
        counts.append(
            (
                await subject_count(env, "visitor", "alice"),
                await subject_count(env, "network", "net-1"),
                await pool_count(env, "public"),
            )
        )
    # refunded, refunded, then it counts: the third block leaves one question counted
    assert counts == [(0, 0, 0), (0, 0, 0), (1, 1, 1)]
    assert await spend(env, "public") == (Decimal(0), Decimal("0.3"))  # all costs stay
    refunds = await row(
        env, "SELECT refunds_blocked FROM app.subject_usage WHERE kind = 'visitor'"
    )
    assert refunds == (2,)


async def test_a_changed_refund_limit_applies_to_the_next_block(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, refund_blocked_max=0, **ROOMY)
    run = await submit(env, "alice")
    await finish(env, run, RunStatus.BLOCKED)
    assert await subject_count(env, "visitor", "alice") == 1  # no refund at 0
    await settings(env, refund_blocked_max=1)
    run = await submit(env, "alice")
    await finish(env, run, RunStatus.BLOCKED)
    assert await subject_count(env, "visitor", "alice") == 1  # 2 counted, 1 refunded


async def test_blocked_refunds_are_limited_per_visitor_not_overall(
    budget_env: Env,
) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    for user in ("a", "b"):
        for _ in range(2):
            await finish(env, await submit(env, user), RunStatus.BLOCKED)
        assert await subject_count(env, "visitor", user) == 0
    assert await pool_count(env, "public") == 0


async def test_link_refunds_use_the_links_counts(budget_env: Env) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    link = await make_link(env)
    for _ in range(3):
        await finish(env, await link_run(env, link), RunStatus.BLOCKED)
    assert (
        await subject_count(env, "link", str(link)) == 1
    )  # two refunded, the third counts
    assert await pool_count(env, "links") == 1
    assert await pool_count(env, "public") == 0
    assert await spend(env, "links") == (Decimal(0), Decimal("0.3"))
    assert await spend(env, "public") == (Decimal(0), Decimal(0))


async def test_good_answers_and_abstentions_are_not_refunded(budget_env: Env) -> None:
    env = budget_env
    await settings(env, **ROOMY)
    await finish(env, await submit(env, "alice"), RunStatus.SUCCEEDED)
    await finish(env, await submit(env, "alice"), RunStatus.ABSTAINED)
    assert await subject_count(env, "visitor", "alice") == 2
    assert await pool_count(env, "public") == 2


async def test_a_refund_frees_the_visitor_for_another_question(budget_env: Env) -> None:
    env = budget_env
    await settings(env, public_visitor_limit=1, **ROOMY)
    run = await submit(env, "alice")
    with pytest.raises(VisitorLimitError):
        await submit(env, "alice")
    await finish(env, run, RunStatus.FAILED)
    await submit(env, "alice")  # the failed one no longer counts


async def test_claim_failing_a_run_with_no_attempts_left_refunds_it(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, True)
    for _ in range(env.store.max_attempts):
        claim = await env.store.claim(run.run_id)
        assert claim is not None
        await env.sql(
            "UPDATE app.runs SET lease_expires_at = now() - interval '1 second'"
            " WHERE run_id = %s",
            (run.run_id,),
        )
    assert await env.store.claim(run.run_id) is None  # fails it: no attempts remain
    assert (await row(env, "SELECT status FROM app.runs"))[0] == "failed"
    assert await subject_count(env, "visitor", "alice") == 0
    assert (await row(env, "SELECT refund_kind FROM app.runs"))[0] == "system_error"


# --- the sweep -----------------------------------------------------------------------------------


async def age(env: Env, run_id: UUID, seconds: int) -> None:
    await env.sql(
        "UPDATE app.runs SET created_at = now() - make_interval(secs => %s) WHERE run_id = %s",
        (seconds, run_id),
    )


async def test_sweep_gives_back_a_question_whose_run_never_started(
    budget_env: Env,
) -> None:
    """Screened, accepted and counted, but nobody ever opened its event stream (the page lost the
    connection): no run started, so the question is given back. It is the same refund as a blocked
    answer, so it is limited per visitor per day (see the next test)."""
    env = budget_env
    old = await submit(env, "alice")
    await env.store.record_screen(old.run_id, True)  # screened, then the page lost it
    fresh = await submit(env, "bob")
    await age(env, old.run_id, 3600)
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (1, 1)
    assert (await env.store.get(old.run_id)).status is RunStatus.FAILED  # type: ignore[union-attr]
    assert (await env.store.get(fresh.run_id)).status is RunStatus.QUEUED  # type: ignore[union-attr]
    assert await spend(env, "public") == (
        Decimal("0.5"),
        Decimal(0),
    )  # only fresh's reserve
    assert await subject_count(env, "visitor", "alice") == 0  # given back
    assert await pool_count(env, "public") == 1  # only bob's is still counted
    assert (
        await row(
            env, "SELECT refund_kind FROM app.runs WHERE run_id = %s", (old.run_id,)
        )
    )[0] == "system_error"
    again = await env.store.sweep_abandoned()
    assert (again.failed, again.settled) == (0, 0)


async def test_unstarted_refunds_cannot_be_used_to_get_past_the_limits(
    budget_env: Env,
) -> None:
    """A visitor who posts questions and never opens their streams gets back at most
    refund_blocked_max a day, shared with blocked-answer refunds. The rest count."""
    env = budget_env
    await settings(env, **ROOMY)
    runs = [await submit(env, "alice") for _ in range(4)]
    for run in runs:
        await env.store.record_screen(run.run_id, True)
        await age(env, run.run_id, 3600)
    await env.store.sweep_abandoned()
    assert await subject_count(env, "visitor", "alice") == 2  # 4 asked, 2 given back
    assert await row(
        env, "SELECT refunds_blocked FROM app.subject_usage WHERE kind = 'visitor'"
    ) == (2,)
    blocked = await submit(env, "alice")
    await finish(env, blocked, RunStatus.BLOCKED)
    assert await subject_count(env, "visitor", "alice") == 3  # the cap is already used


async def test_sweep_keeps_the_count_of_a_run_that_did_start(budget_env: Env) -> None:
    """Claimed, so it started, then its worker vanished: the question counts."""
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, True)
    assert await env.store.claim(run.run_id) is not None
    await env.sql(
        "UPDATE app.runs SET lease_expires_at = now() - interval '1 hour' WHERE run_id = %s",
        (run.run_id,),
    )
    await env.store.sweep_abandoned()
    assert await subject_count(env, "visitor", "alice") == 1
    assert (await row(env, "SELECT refund_kind FROM app.runs"))[0] is None


async def test_sweep_refunds_a_run_that_never_got_a_screening_verdict(
    budget_env: Env,
) -> None:
    """Model Armor was down while the question was submitted (G5): a system error, not the
    visitor's doing, so the question is given back. The reserve is released at zero cost."""
    env = budget_env
    run = await submit(env, "alice")  # queued and unscreened
    assert await subject_count(env, "visitor", "alice") == 1
    await age(env, run.run_id, 3600)
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (1, 1)
    assert await subject_count(env, "visitor", "alice") == 0
    assert (await row(env, "SELECT refund_kind FROM app.runs"))[0] == "system_error"
    assert await spend(env, "public") == (Decimal(0), Decimal(0))


async def test_sweep_keeps_the_recorded_cost_of_an_abandoned_running_run(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, True)
    claim = await env.store.claim(run.run_id)
    assert claim is not None
    await env.store.add_usage(run.run_id, claim.lease_token, 50, Decimal("0.31"))
    await env.sql(
        "UPDATE app.runs SET lease_expires_at = now() - interval '1 hour' WHERE run_id = %s",
        (run.run_id,),
    )
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (1, 1)
    assert await spend(env, "public") == (Decimal(0), Decimal("0.31"))


async def test_sweep_leaves_a_run_whose_lease_only_just_expired(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.store.record_screen(run.run_id, True)
    assert await env.store.claim(run.run_id) is not None
    await env.sql(
        "UPDATE app.runs SET lease_expires_at = now() - interval '5 seconds' WHERE run_id = %s",
        (run.run_id,),
    )  # a reconnecting stream can still resume it
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (0, 0)
    assert (await env.store.get(run.run_id)).status is RunStatus.RUNNING  # type: ignore[union-attr]


async def test_two_sweeps_at_once_settle_a_run_once(budget_env: Env) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await age(env, run.run_id, 3600)
    results = await asyncio.gather(*[env.store.sweep_abandoned() for _ in range(5)])
    assert sum(r.settled for r in results) == 1 and sum(r.failed for r in results) == 1
    assert await spend(env, "public") == (Decimal(0), Decimal(0))


async def test_a_sweep_racing_with_a_normal_finish_settles_only_once(
    budget_env: Env,
) -> None:
    env = budget_env
    for round_ in range(5):  # a few rounds: the interleaving is not fixed
        run = await submit(env, f"u{round_}")
        await env.store.record_screen(run.run_id, True)
        claim = await env.store.claim(run.run_id)
        assert claim is not None
        await env.store.add_usage(run.run_id, claim.lease_token, 10, Decimal("0.2"))
        # The lease has expired long ago, so the sweep may take it while the worker finishes.
        await env.sql(
            "UPDATE app.runs SET lease_expires_at = now() - interval '1 hour' WHERE run_id = %s",
            (run.run_id,),
        )
        finishing = env.store.update_status(
            run.run_id,
            claim.lease_token,
            ResearchResult(run_id=run.run_id, status=RunStatus.FAILED),
        )
        outcomes = await asyncio.gather(
            finishing, env.store.sweep_abandoned(), return_exceptions=True
        )
        assert not any(
            isinstance(o, BaseException) and not isinstance(o, LeaseLostError)
            for o in outcomes
        )
        final = await row(
            env,
            "SELECT status, settled_at IS NOT NULL FROM app.runs WHERE run_id = %s",
            (run.run_id,),
        )
        assert final == ("failed", True)
    # Five runs of $0.20 settled once each, whoever won: nothing double counted or lost.
    assert await spend(env, "public") == (Decimal(0), Decimal("1.0"))


async def test_a_normal_finish_followed_by_a_sweep_changes_nothing(
    budget_env: Env,
) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await finish(env, run, RunStatus.SUCCEEDED, cost="0.2")
    before = (await spend(env, "public"), await pool_count(env, "public"))
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (0, 0)
    assert before == (await spend(env, "public"), await pool_count(env, "public"))


async def test_sweep_settles_a_finished_run_left_unsettled(budget_env: Env) -> None:
    env = budget_env
    run = await submit(env, "alice")
    await env.sql(
        "UPDATE app.runs SET status = 'failed', finished_at = now() WHERE run_id = %s",
        (run.run_id,),
    )  # as if a crash had stopped the run before its accounting
    result = await env.store.sweep_abandoned()
    assert (result.failed, result.settled) == (0, 1)
    assert await spend(env, "public") == (Decimal(0), Decimal(0))


# --- migration 006 keeps existing data ----------------------------------------------------------


@pytest.fixture
def empty_db_url() -> Iterator[str]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"mig006_{uuid.uuid4().hex[:10]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(url, dbname=name)
    finally:
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


@pytest.mark.filterwarnings("ignore::pytest.PytestWarning")
def test_migration_006_keeps_existing_data(empty_db_url: str) -> None:
    migrations = m.load_migrations()
    before = [x for x in migrations if x.name < "006"]
    assert "006_budgets.sql" in [x.name for x in migrations]
    session_id, run_id = uuid.uuid4(), uuid.uuid4()
    with psycopg.connect(empty_db_url) as conn:
        m.migrate(conn, before)
        conn.execute("UPDATE app.controls SET kill_switch = true")
        conn.execute(
            "INSERT INTO app.users (user_id, email) VALUES ('old', 'o@x.invalid')"
        )
        conn.execute(
            "INSERT INTO app.sessions (session_id, user_id) VALUES (%s, 'old')",
            (session_id,),
        )
        conn.execute(
            "INSERT INTO app.runs (run_id, session_id, idempotency_key, mode, content_sha256,"
            " status, screened, finished_at) VALUES (%s, %s, 'old-key-1', 'agentic', %s,"
            " 'succeeded', true, now())",
            (run_id, session_id, "0" * 64),
        )
        conn.execute("INSERT INTO app.usage VALUES ('old', '2026-12-01', 7)")
        conn.execute("INSERT INTO app.usage_global VALUES ('2026-12-01', 42)")
        conn.commit()
        m.migrate(conn, migrations)
        controls = conn.execute(
            "SELECT kill_switch, public_visitor_limit, public_daily_limit, max_inflight_runs"
            " FROM app.controls"
        ).fetchone()
        assert controls == (True, 5, 25, 3)  # the old row and its value are kept
        assert conn.execute("SELECT questions FROM app.usage").fetchone() == (
            7,
        )  # untouched
        assert conn.execute("SELECT questions FROM app.usage_global").fetchone() == (
            42,
        )
        assert conn.execute(
            "SELECT questions FROM app.subject_usage WHERE kind = 'visitor' AND subject = 'old'"
        ).fetchone() == (7,)
        assert conn.execute(
            "SELECT pool, questions FROM app.pool_usage"
        ).fetchone() == ("public", 42)
        kept = conn.execute(
            "SELECT pool, reserved_usd, settled_at IS NOT NULL, quota_day IS NOT NULL"
            " FROM app.runs"
        ).fetchone()
        assert kept == ("public", Decimal(0), True, True)
        assert conn.execute("SELECT count(*) FROM app.messages").fetchone() == (0,)
        assert m.migrate(conn, migrations).applied == []  # a second run is a no-op
