"""Postgres adapters for the app schema (ADR 0008): one class, because the ports share tables.

Every method is atomic. Lease and quota decisions use the database clock (now()). The lease check
and the write that depends on it are one statement or one locked transaction.

G3 (ADR 0019). A new run is admitted in one transaction that first locks the single settings row
(so submissions are serialized and every limit is read fresh), then checks the kill switch, the
busy limit, the question counts and the spend reserve, and refuses with its own error if any
fails, which rolls everything back. Settling and refunding take their rows in the same order as
admission (subject, network, pool, spend), so they cannot deadlock with it, and run exactly once,
guarded by app.runs.settled_at.
"""

import hashlib
import hmac
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from core.contracts import (
    AgentContext,
    AgentMessage,
    Allowance,
    CitablePassage,
    Claim,
    CreateSessionResponse,
    LoadedSession,
    PoolName,
    ResearchResult,
    RetentionResult,
    Run,
    RunEvent,
    RunStatus,
    SessionMessage,
    StageEvent,
    SweepResult,
    ToolEvent,
)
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
    QuotaExceededError,
    SpendCapError,
    VisitorLimitError,
)
from core.ports import LinkCheck
from psycopg import AsyncConnection
from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

RUN_COLS = (
    "run_id, session_id, idempotency_key, mode, status, screened, attempts, tokens, "
    "est_cost_usd, created_at, started_at, finished_at"
)
HELD = "lease_token = %s AND lease_expires_at > now() AND status = 'running'"
TERMINAL = {
    RunStatus.SUCCEEDED,
    RunStatus.ABSTAINED,
    RunStatus.BLOCKED,
    RunStatus.FAILED,
}


def run_from(row: tuple[Any, ...]) -> Run:
    return Run(
        run_id=row[0],
        session_id=row[1],
        idempotency_key=row[2],
        mode=row[3],
        status=RunStatus(row[4]),
        screened=row[5],
        attempts=row[6],
        tokens=row[7],
        est_cost_usd=Decimal(row[8]),
        created_at=row[9],
        started_at=row[10],
        finished_at=row[11],
    )


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def passage_from(row: tuple[Any, ...]) -> CitablePassage:
    return CitablePassage(
        passage_id=row[0],
        document_id=row[1],
        section=row[2],
        source_url=row[3],
        text=row[4],
    )


TODAY = "(now() AT TIME ZONE 'utc')::date"
CONTROL_COLS = (
    "kill_switch, public_visitor_limit, public_network_limit, public_daily_limit, "
    "public_cap_usd, links_daily_limit, links_cap_usd, run_reserve_usd, max_inflight_runs, "
    "max_inflight_public, refund_blocked_max, abandon_after_seconds"
)
# Why a run is being settled: see PgStore.settle_run.
Outcome = Literal["ok", "g5", "blocked", "failed", "abandoned", "unstarted"]


@dataclass(frozen=True)
class Controls:
    """The settings row of app.controls (ADR 0019). Read inside each G3 transaction."""

    kill_switch: bool
    public_visitor_limit: int
    public_network_limit: int
    public_daily_limit: int
    public_cap_usd: Decimal
    links_daily_limit: int
    links_cap_usd: Decimal
    run_reserve_usd: Decimal
    max_inflight_runs: int
    max_inflight_public: int
    refund_blocked_max: int
    abandon_after_seconds: int


PASSAGE_SQL = (
    "SELECT p.passage_id, p.document_id, p.section, d.source_url, p.text "
    "FROM knowledge.passages p JOIN knowledge.documents d USING (document_id)"
)


class PgStore:
    """Implements UserRepository, SessionRepository, QuotaRepository, RunRepository,
    RunEventRepository and AuditLog (not EvidenceRepository: see PgEvidence)."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        lease_seconds: int = 90,
        max_attempts: int = 2,
        limit_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        self.pool = pool
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        # Local development only (API_LOCAL_IDENTITY): values that replace the same-named setting
        # of app.controls, for example public_visitor_limit. Empty in production.
        self.limit_overrides: dict[str, Any] = dict(limit_overrides or {})

    async def ready(self) -> bool:
        try:
            async with self.pool.connection() as conn:
                await conn.execute("SELECT 1")
        except Exception:  # noqa: BLE001  any failure means not ready
            return False
        return True

    # AuditLog, UserRepository

    async def record(
        self,
        event_type: Literal[
            "authentication_failed", "ownership_denied", "link_redeem_failed"
        ],
        user_id: str | None = None,
        session_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO app.audit (user_id, event_type, session_id, run_id)"
                " VALUES (%s, %s, %s, %s)",
                (user_id, event_type, session_id, run_id),
            )

    async def upsert(self, user_id: str, email: str | None) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO app.users (user_id, email) VALUES (%s, %s)"
                " ON CONFLICT (user_id) DO UPDATE"
                " SET email = coalesce(EXCLUDED.email, app.users.email)",
                (user_id, email),
            )

    # LinkRepository

    async def redeem_link(self, link_id: UUID, secret_sha256: str) -> LinkCheck:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT secret_sha256, revoked, expires_at <= now() FROM app.access_links"
                " WHERE link_id = %s",
                (link_id,),
            )
            row = await cur.fetchone()
        if row is None or not hmac.compare_digest(row[0], secret_sha256):
            return "unknown"
        if row[1]:
            return "revoked"
        return "expired" if row[2] else "ok"

    # SessionRepository

    async def create(self, user_id: str) -> CreateSessionResponse:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO app.sessions (session_id, user_id) VALUES (%s, %s)"
                " RETURNING session_id, created_at",
                (uuid4(), user_id),
            )
            row = await cur.fetchone()
        assert row is not None
        return CreateSessionResponse(session_id=row[0], created_at=row[1])

    async def _summary(self, conn: AsyncConnection, session_id: UUID) -> str | None:
        cur = await conn.execute(
            "SELECT content FROM app.summaries WHERE session_id = %s"
            " ORDER BY summary_id DESC LIMIT 1",
            (session_id,),
        )
        row = await cur.fetchone()
        return None if row is None else str(row[0])

    async def latest(self, user_id: str, within_seconds: int) -> LoadedSession | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT m.session_id FROM app.messages m"
                " JOIN app.sessions s ON s.session_id = m.session_id"
                " WHERE s.user_id = %s AND m.created_at > now() - make_interval(secs => %s)"
                " ORDER BY m.message_id DESC LIMIT 1",
                (user_id, within_seconds),
            )
            found = await cur.fetchone()
        return None if found is None else await self.load(found[0], user_id)

    async def load(self, session_id: UUID, user_id: str) -> LoadedSession | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT created_at FROM app.sessions WHERE session_id = %s AND user_id = %s",
                (session_id, user_id),
            )
            session = await cur.fetchone()
            if session is None:
                return None
            cur = await conn.execute(
                "SELECT role, content, created_at, result FROM app.messages"
                " WHERE session_id = %s ORDER BY message_id",
                (session_id,),
            )
            messages = [
                SessionMessage(
                    role=r[0],
                    content=r[1],
                    created_at=r[2],
                    result=None
                    if r[3] is None
                    else ResearchResult.model_validate(r[3]),
                )
                for r in await cur.fetchall()
            ]
            summary = await self._summary(conn, session_id)
        return LoadedSession(
            session_id=session_id,
            user_id=user_id,
            created_at=session[0],
            summary=summary,
            messages=messages,
        )

    async def load_agent_context(
        self, session_id: UUID, user_id: str
    ) -> AgentContext | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT 1 FROM app.sessions WHERE session_id = %s AND user_id = %s",
                (session_id, user_id),
            )
            if await cur.fetchone() is None:
                return None
            cur = await conn.execute(
                "SELECT m.role, m.content FROM app.messages m"
                " JOIN app.runs r ON r.run_id = m.run_id"
                " WHERE m.session_id = %s AND r.status IN ('succeeded', 'abstained')"
                " ORDER BY m.message_id",
                (session_id,),
            )
            messages = [
                AgentMessage(role=r[0], content=r[1]) for r in await cur.fetchall()
            ]
            summary = await self._summary(conn, session_id)
        return AgentContext(summary=summary, messages=messages)

    # QuotaRepository

    async def kill_switch_engaged(self) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT kill_switch FROM app.controls")
            row = await cur.fetchone()
        return bool(row and row[0])

    async def allowance(
        self,
        user_id: str,
        *,
        link_id: UUID | None = None,
        network_hash: str | None = None,
    ) -> Allowance:
        async with self.pool.connection() as conn:
            c = await self._controls(conn, lock=False)
            cur = await conn.execute(
                f"SELECT (({TODAY} + 1)::timestamp AT TIME ZONE 'utc')"
            )
            row = await cur.fetchone()
            assert row is not None
            resets_at = row[0]
            pool: PoolName = "links" if link_id else "public"
            kind, subject = ("link", str(link_id)) if link_id else ("visitor", user_id)
            cur = await conn.execute(
                f"SELECT questions FROM app.subject_usage"
                f" WHERE kind = %s AND subject = %s AND day = {TODAY}",
                (kind, subject),
            )
            found = await cur.fetchone()
            used = int(found[0]) if found else 0
            limit = c.public_visitor_limit
            status: Literal[
                "open",
                "paused",
                "shared_limit",
                "link_expired",
                "link_revoked",
                "link_unavailable",
            ] = "open"
            if link_id:
                cur = await conn.execute(
                    "SELECT daily_limit, revoked, expires_at <= now() FROM app.access_links"
                    " WHERE link_id = %s",
                    (link_id,),
                )
                link = await cur.fetchone()
                if link is None:
                    limit, status = 0, "link_unavailable"
                else:
                    limit = int(link[0])
                    if link[1]:
                        status = "link_revoked"
                    elif link[2]:
                        status = "link_expired"
            if status == "open" and c.kill_switch:
                status = "paused"
            if status == "open" and await self._shared_limit_reached(
                conn, c, pool, network_hash
            ):
                status = "shared_limit"
        return Allowance(
            pool=pool,
            limit=limit,
            used=used,
            remaining=max(0, limit - used),
            status=status,
            resets_at=resets_at,
        )

    async def _shared_limit_reached(
        self,
        conn: AsyncConnection,
        c: Controls,
        pool: PoolName,
        network_hash: str | None,
    ) -> bool:
        """Whether a limit shared with others stops this caller: the pool total, the pool's
        spend cap, or (public only) the network."""
        cur = await conn.execute(
            f"SELECT coalesce((SELECT questions FROM app.pool_usage"
            f"                 WHERE pool = %s AND day = {TODAY}), 0),"
            f" coalesce((SELECT reserved_usd + spent_usd FROM app.spend"
            f"           WHERE pool = %s AND day = {TODAY}), 0)",
            (pool, pool),
        )
        row = await cur.fetchone()
        assert row is not None
        questions, spend = row
        total, cap = (
            (c.links_daily_limit, c.links_cap_usd)
            if pool == "links"
            else (c.public_daily_limit, c.public_cap_usd)
        )
        if questions >= total or spend + c.run_reserve_usd > cap:
            return True
        if pool == "public" and network_hash:
            cur = await conn.execute(
                f"SELECT questions FROM app.subject_usage"
                f" WHERE kind = 'network' AND subject = %s AND day = {TODAY}",
                (network_hash,),
            )
            net = await cur.fetchone()
            return bool(net and net[0] >= c.public_network_limit)
        return False

    async def was_refunded(self, run_id: UUID) -> bool | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT settled_at IS NOT NULL, refund_kind FROM app.runs WHERE run_id = %s",
                (run_id,),
            )
            row = await cur.fetchone()
        if row is None or not row[0]:
            return None
        return row[1] is not None

    async def purge_expired(self) -> RetentionResult:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "SELECT retention_days, network_hash_days FROM app.controls"
            )
            row = await cur.fetchone()
            assert row is not None
            keep_days, hash_days = row
            cur = await conn.execute(
                "DELETE FROM app.sessions s WHERE starts_with(s.user_id, 'v_')"
                " AND s.created_at < now() - make_interval(days => %s)"
                " AND NOT EXISTS (SELECT 1 FROM app.runs r WHERE r.session_id = s.session_id"
                "                 AND r.settled_at IS NULL) RETURNING 1",
                (keep_days,),
            )
            sessions = len(await cur.fetchall())
            cur = await conn.execute(
                "DELETE FROM app.users u WHERE starts_with(u.user_id, 'v_')"
                " AND u.created_at < now() - make_interval(days => %s)"
                " AND NOT EXISTS (SELECT 1 FROM app.sessions s WHERE s.user_id = u.user_id)"
                " RETURNING 1",
                (keep_days,),
            )
            visitors = len(await cur.fetchall())
            cur = await conn.execute(
                "UPDATE app.runs SET network_hash = NULL WHERE network_hash IS NOT NULL"
                " AND created_at < now() - make_interval(days => %s) RETURNING 1",
                (hash_days,),
            )
            hashes = len(await cur.fetchall())
            await conn.execute(
                f"DELETE FROM app.subject_usage WHERE (kind = 'network' AND day <"
                f" {TODAY} - %s) OR day < {TODAY} - %s",
                (hash_days, keep_days),
            )
        return RetentionResult(
            sessions_deleted=sessions,
            visitors_deleted=visitors,
            network_hashes_cleared=hashes,
        )

    async def _controls(self, conn: AsyncConnection, *, lock: bool) -> Controls:
        """The settings, with local overrides. lock=True takes the row lock that serializes
        admissions, so concurrent submissions cannot both pass a count, a slot or a cap."""
        cur = await conn.execute(
            f"SELECT {CONTROL_COLS} FROM app.controls" + (" FOR UPDATE" if lock else "")  # type: ignore[arg-type]
        )
        row = await cur.fetchone()
        assert row is not None, "app.controls has no row"
        controls = Controls(*row)
        return (
            replace(controls, **self.limit_overrides)
            if self.limit_overrides
            else controls
        )

    async def _check_busy(
        self, conn: AsyncConnection, c: Controls, pool: PoolName, run_id: UUID
    ) -> None:
        """Runs in flight: queued and not yet abandoned, or running under a live lease. A public
        question needs a free slot in total and for the public pool; a link question needs a
        free slot in total, so one slot is always left for recruiter links."""
        cur = await conn.execute(
            "SELECT count(*) FILTER (WHERE pool = 'public'), count(*) FROM app.runs"
            " WHERE run_id <> %s AND settled_at IS NULL AND ("
            " (status = 'queued' AND created_at > now() - make_interval(secs => %s))"
            " OR (status = 'running' AND lease_expires_at > now()))",
            (run_id, c.abandon_after_seconds),
        )
        row = await cur.fetchone()
        assert row is not None
        public_in_flight, in_flight = row
        if in_flight >= c.max_inflight_runs:
            raise BusyError
        if pool == "public" and public_in_flight >= c.max_inflight_public:
            raise BusyError

    async def _bump(
        self,
        conn: AsyncConnection,
        kind: Literal["visitor", "network", "link"],
        subject: str,
        limit: int,
        refusal: type[QuotaExceededError],
    ) -> None:
        if limit <= 0:  # an INSERT would pass the first question without checking
            raise refusal
        cur = await conn.execute(
            f"INSERT INTO app.subject_usage (kind, subject, day, questions)"
            f" VALUES (%s, %s, {TODAY}, 1)"
            f" ON CONFLICT (kind, subject, day) DO UPDATE"
            f" SET questions = app.subject_usage.questions + 1"
            f" WHERE app.subject_usage.questions < %s RETURNING questions",
            (kind, subject, limit),
        )
        if await cur.fetchone() is None:
            raise refusal

    async def _bump_pool(
        self, conn: AsyncConnection, pool: PoolName, limit: int
    ) -> None:
        if limit <= 0:
            raise PoolLimitError
        cur = await conn.execute(
            f"INSERT INTO app.pool_usage (pool, day, questions)"
            f" VALUES (%s, {TODAY}, 1)"
            f" ON CONFLICT (pool, day) DO UPDATE"
            f" SET questions = app.pool_usage.questions + 1"
            f" WHERE app.pool_usage.questions < %s RETURNING questions",
            (pool, limit),
        )
        if await cur.fetchone() is None:
            raise PoolLimitError

    async def _check_link(self, conn: AsyncConnection, link_id: UUID | None) -> int:
        """The link's daily allowance. Raises if it is unknown, revoked or expired."""
        if link_id is None:
            raise LinkUnavailableError
        cur = await conn.execute(
            "SELECT daily_limit, revoked, expires_at <= now() FROM app.access_links"
            " WHERE link_id = %s",
            (link_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise LinkUnavailableError
        if row[1]:
            raise LinkRevokedError
        if row[2]:
            raise LinkExpiredError
        return int(row[0])

    async def _reserve(
        self, conn: AsyncConnection, pool: PoolName, reserve: Decimal, cap: Decimal
    ) -> None:
        """Reserve the run's maximum cost against the pool's cap for today."""
        if reserve > cap:  # the INSERT below would not check a first row
            raise SpendCapError
        cur = await conn.execute(
            f"INSERT INTO app.spend (pool, day, reserved_usd, spent_usd)"
            f" VALUES (%s, {TODAY}, %s, 0)"
            f" ON CONFLICT (pool, day) DO UPDATE"
            f" SET reserved_usd = app.spend.reserved_usd + %s"
            f" WHERE app.spend.reserved_usd + app.spend.spent_usd + %s <= %s"
            f" RETURNING reserved_usd",
            (pool, reserve, reserve, reserve, cap),
        )
        if await cur.fetchone() is None:
            raise SpendCapError

    async def settle_run(self, run_id: UUID, outcome: Outcome) -> bool:
        """Settle one run's budget in its own transaction. True if this call did it."""
        async with self.pool.connection() as conn, conn.transaction():
            return await self._settle(conn, run_id, outcome)

    async def _settle(
        self, conn: AsyncConnection, run_id: UUID, outcome: Outcome
    ) -> bool:
        """Replace the run's reserve by its recorded cost, and refund its question if it earns one.

        Exactly once: the first caller sets settled_at and does the work; any other caller (a
        second finish, the sweep) finds it set and does nothing. outcome:
        ok (succeeded or abstained), g5 (blocked before any model call: counts), blocked (G6 or
        G7: refunded up to refund_blocked_max a day), failed (a system error: always refunded),
        unstarted (screened and accepted, but no worker ever claimed it, so no run started:
        refunded under the same daily cap as blocked, so it cannot be used to get past the limits),
        abandoned (a run that started and then nobody drove it: counts). The cost is kept in the
        cap in every case.
        """
        cur = await conn.execute(
            "UPDATE app.runs SET settled_at = now() WHERE run_id = %s AND settled_at IS NULL"
            " RETURNING pool, link_id, network_hash, quota_day, reserved_usd, est_cost_usd,"
            " session_id",
            (run_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return False
        pool, link_id, network_hash, day, reserved, cost, session_id = row
        refund: Literal["system_error", "blocked"] | None = None
        if outcome in ("failed", "blocked", "unstarted"):
            c = await self._controls(conn, lock=False)
            if pool == "links":
                kind, subject = "link", str(link_id)
            else:
                cur = await conn.execute(
                    "SELECT user_id FROM app.sessions WHERE session_id = %s",
                    (session_id,),
                )
                owner = await cur.fetchone()
                assert owner is not None
                kind, subject = "visitor", str(owner[0])
            # Rows are taken in the order of admission: subject, network, pool, spend.
            if outcome == "failed":
                cur = await conn.execute(
                    "UPDATE app.subject_usage SET questions = GREATEST(questions - 1, 0)"
                    " WHERE kind = %s AND subject = %s AND day = %s RETURNING questions",
                    (kind, subject, day),
                )
                granted = await cur.fetchone() is not None
                refund = "system_error"
            else:  # blocked or unstarted: both draw on the same daily allowance of refunds
                cur = await conn.execute(
                    "UPDATE app.subject_usage SET questions = GREATEST(questions - 1, 0),"
                    " refunds_blocked = refunds_blocked + 1"
                    " WHERE kind = %s AND subject = %s AND day = %s AND refunds_blocked < %s"
                    " RETURNING questions",
                    (kind, subject, day, c.refund_blocked_max),
                )
                granted = await cur.fetchone() is not None
                # The column and the label predate "unstarted"; its kind is a system error.
                refund = "blocked" if outcome == "blocked" else "system_error"
            if granted:
                if network_hash:
                    await conn.execute(
                        "UPDATE app.subject_usage SET questions = GREATEST(questions - 1, 0)"
                        " WHERE kind = 'network' AND subject = %s AND day = %s",
                        (network_hash, day),
                    )
                await conn.execute(
                    "UPDATE app.pool_usage SET questions = GREATEST(questions - 1, 0)"
                    " WHERE pool = %s AND day = %s",
                    (pool, day),
                )
                await conn.execute(
                    "UPDATE app.runs SET refund_kind = %s WHERE run_id = %s",
                    (refund, run_id),
                )
        await conn.execute(
            "INSERT INTO app.spend (pool, day, reserved_usd, spent_usd) VALUES (%s, %s, 0, %s)"
            " ON CONFLICT (pool, day) DO UPDATE SET"
            " reserved_usd = GREATEST(app.spend.reserved_usd - %s, 0),"
            " spent_usd = app.spend.spent_usd + %s",
            (pool, day, cost, reserved, cost),
        )
        return True

    async def sweep_abandoned(self) -> SweepResult:
        """Fail runs nobody is driving and settle them; settle finished runs left unsettled.

        Each run is handled in its own transaction. The state change locks the run's row, so a
        sweep racing with a normal finish either fails the run first (the finish then loses
        its lease) or finds it already finished; settle runs once either way.
        """
        async with self.pool.connection() as conn:
            c = await self._controls(conn, lock=False)
            cur = await conn.execute(
                "SELECT run_id FROM app.runs WHERE settled_at IS NULL AND ("
                " status IN ('succeeded', 'abstained', 'blocked', 'failed')"
                " OR (status = 'queued' AND created_at < now() - make_interval(secs => %s))"
                " OR (status = 'running'"
                "     AND lease_expires_at < now() - make_interval(secs => %s)))"
                " ORDER BY created_at",
                (c.abandon_after_seconds, c.abandon_after_seconds),
            )
            candidates = [r[0] for r in await cur.fetchall()]
        failed = settled = 0
        for run_id in candidates:
            async with self.pool.connection() as conn, conn.transaction():
                cur = await conn.execute(
                    "SELECT status FROM app.runs WHERE run_id = %s AND settled_at IS NULL"
                    " FOR UPDATE",
                    (run_id,),
                )
                before = await cur.fetchone()
                cur = await conn.execute(
                    "UPDATE app.runs SET status = 'failed', lease_token = NULL,"
                    " lease_expires_at = NULL, finished_at = now()"
                    " WHERE run_id = %s AND settled_at IS NULL AND ("
                    " (status = 'queued' AND created_at < now() - make_interval(secs => %s))"
                    " OR (status = 'running'"
                    "     AND lease_expires_at < now() - make_interval(secs => %s)))"
                    " RETURNING screened",
                    (run_id, c.abandon_after_seconds, c.abandon_after_seconds),
                )
                found = await cur.fetchone()
                failed += 1 if found else 0
                # A run that never got a screening verdict is the system's failure, not the
                # visitor's: the screener was down (or this API stopped) during the request that
                # made it. A run that was screened but never claimed never started: the page lost
                # it, so it is given back (under the daily cap). A run that was claimed and then
                # abandoned did start, and counts.
                outcome: Outcome = "abandoned"
                if found and not found[0]:
                    outcome = "failed"
                elif found and before is not None and before[0] == "queued":
                    outcome = "unstarted"
                settled += 1 if await self._settle(conn, run_id, outcome) else 0
        return SweepResult(failed=failed, settled=settled)

    # RunRepository

    async def create_run(
        self,
        session_id: UUID,
        user_id: str,
        idempotency_key: str,
        mode: Literal["baseline", "agentic"],
        content: str,
        *,
        pool: PoolName = "public",
        link_id: UUID | None = None,
        network_hash: str | None = None,
    ) -> Run:
        digest = content_hash(content)
        run_id = uuid4()
        async with self.pool.connection() as conn, conn.transaction():
            c = await self._controls(conn, lock=True)
            try:
                cur = await conn.execute(
                    f"INSERT INTO app.runs (run_id, session_id, idempotency_key, mode,"
                    f" content_sha256, pool, link_id, network_hash, quota_day, reserved_usd)"
                    f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {TODAY}, %s)"
                    f" ON CONFLICT (session_id, idempotency_key) DO NOTHING"
                    f" RETURNING {RUN_COLS}",
                    (
                        run_id, session_id, idempotency_key, mode, digest,
                        pool, link_id, network_hash, c.run_reserve_usd,
                    ),
                )  # fmt: skip
            except ForeignKeyViolation as exc:
                if "link" in (exc.diag.constraint_name or ""):
                    raise LinkUnavailableError from None  # no such link
                raise
            row = await cur.fetchone()
            if row is None:
                cur = await conn.execute(
                    f"SELECT {RUN_COLS}, content_sha256 FROM app.runs"
                    f" WHERE session_id = %s AND idempotency_key = %s",
                    (session_id, idempotency_key),
                )
                existing = await cur.fetchone()
                assert existing is not None
                if (existing[3], existing[12]) != (mode, digest):
                    raise IdempotencyConflictError
                return run_from(existing)
            # A new run. Any refusal below rolls back the run and every count.
            if c.kill_switch:
                raise KillSwitchEngagedError
            await self._check_busy(conn, c, pool, run_id)
            if pool == "links":
                link_limit = await self._check_link(conn, link_id)
                await self._bump(conn, "link", str(link_id), link_limit, LinkLimitError)
                await self._bump_pool(conn, "links", c.links_daily_limit)
                await self._reserve(conn, "links", c.run_reserve_usd, c.links_cap_usd)
            else:
                await self._bump(
                    conn, "visitor", user_id, c.public_visitor_limit, VisitorLimitError
                )
                if network_hash:
                    await self._bump(
                        conn, "network", network_hash, c.public_network_limit,
                        NetworkLimitError,
                    )  # fmt: skip
                await self._bump_pool(conn, "public", c.public_daily_limit)
                await self._reserve(conn, "public", c.run_reserve_usd, c.public_cap_usd)
            await conn.execute(
                "INSERT INTO app.messages (session_id, run_id, role, content)"
                " VALUES (%s, %s, 'user', %s)",
                (session_id, row[0], content),
            )
            return run_from(row)

    async def record_screen(self, run_id: UUID, passed: bool) -> Run | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"UPDATE app.runs SET screened = true,"
                f" status = CASE WHEN %s THEN status ELSE 'blocked' END,"
                f" finished_at = CASE WHEN %s THEN NULL ELSE now() END"
                f" WHERE run_id = %s AND status = 'queued' AND NOT screened"
                f" RETURNING {RUN_COLS}",
                (passed, passed, run_id),
            )
            row = await cur.fetchone()
            if row is not None and not passed:
                # No model call was made: release the reserve. The question still counts.
                await self._settle(conn, run_id, "g5")
        return run_from(row) if row else await self.get(run_id)

    async def claim(self, run_id: UUID) -> Claim | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT kill_switch FROM app.controls")
            switch = await cur.fetchone()
            if switch and switch[0]:
                raise KillSwitchEngagedError
            cur = await conn.execute(
                "SELECT status, screened, attempts,"
                " coalesce(lease_expires_at > now(), false) FROM app.runs"
                " WHERE run_id = %s FOR UPDATE",
                (run_id,),
            )
            state = await cur.fetchone()
            if state is None:
                return None
            status, screened, attempts, live = state
            if status == "running":
                if live:
                    return None
                if attempts >= self.max_attempts:
                    await conn.execute(
                        "UPDATE app.runs SET status = 'failed', lease_token = NULL,"
                        " lease_expires_at = NULL, finished_at = now() WHERE run_id = %s",
                        (run_id,),
                    )
                    await self._settle(conn, run_id, "failed")  # a system error
                    return None
            elif not (status == "queued" and screened):
                return None
            token = uuid4()
            cur = await conn.execute(
                f"UPDATE app.runs SET status = 'running', attempts = attempts + 1,"
                f" lease_token = %s, lease_expires_at = now() + make_interval(secs => %s),"
                f" started_at = coalesce(started_at, now()) WHERE run_id = %s"
                f" RETURNING {RUN_COLS}",
                (token, self.lease_seconds, run_id),
            )
            row = await cur.fetchone()
            assert row is not None
            await conn.execute(
                "DELETE FROM app.evidence_refs WHERE run_id = %s", (run_id,)
            )
            cur = await conn.execute(
                "SELECT content FROM app.messages WHERE run_id = %s AND role = 'user'",
                (run_id,),
            )
            question = await cur.fetchone()
            assert question is not None
            return Claim(run=run_from(row), lease_token=token, question=question[0])

    async def renew(self, run_id: UUID, lease_token: UUID) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE app.runs SET lease_expires_at = now() + make_interval(secs => %s)"
                f" WHERE run_id = %s AND {HELD}",
                (self.lease_seconds, run_id, lease_token),
            )
            if cur.rowcount != 1:
                raise LeaseLostError

    async def add_usage(
        self, run_id: UUID, lease_token: UUID, tokens: int, est_cost_usd: Decimal
    ) -> Run:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE app.runs SET tokens = tokens + %s, est_cost_usd = est_cost_usd + %s"
                f" WHERE run_id = %s AND {HELD} RETURNING {RUN_COLS}",
                (tokens, est_cost_usd, run_id, lease_token),
            )
            row = await cur.fetchone()
        if row is None:
            raise LeaseLostError
        return run_from(row)

    async def update_status(
        self, run_id: UUID, lease_token: UUID, result: ResearchResult
    ) -> Run:
        if result.run_id != run_id or result.status not in TERMINAL:
            raise ValueError("result must have a terminal status and this run_id")
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"UPDATE app.runs SET status = %s, finished_at = now(), lease_token = NULL,"
                f" lease_expires_at = NULL WHERE run_id = %s AND {HELD} RETURNING {RUN_COLS}",
                (result.status.value, run_id, lease_token),
            )
            row = await cur.fetchone()
            if row is None:
                raise LeaseLostError
            if result.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED):
                await conn.execute(
                    "INSERT INTO app.messages (session_id, run_id, role, content, result)"
                    " VALUES (%s, %s, 'assistant', %s, %s)",
                    (
                        row[1],
                        run_id,
                        result.answer,
                        Jsonb(result.model_dump(mode="json")),
                    ),
                )
            outcome: Outcome = "ok"
            if result.status is RunStatus.BLOCKED:
                outcome = "blocked"
            elif result.status is RunStatus.FAILED:
                outcome = "failed"
            await self._settle(conn, run_id, outcome)
            return run_from(row)

    async def get(self, run_id: UUID) -> Run | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {RUN_COLS} FROM app.runs WHERE run_id = %s", (run_id,)
            )
            row = await cur.fetchone()
        return run_from(row) if row else None

    async def get_result(self, run_id: UUID) -> ResearchResult | None:
        run = await self.get(run_id)
        if run is None or run.status not in TERMINAL:
            return None
        if run.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED):
            async with self.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT result FROM app.messages WHERE run_id = %s AND role = 'assistant'",
                    (run_id,),
                )
                row = await cur.fetchone()
            if row is not None:
                return ResearchResult.model_validate(row[0])
        refunded = (
            await self.was_refunded(run_id) if run.status is RunStatus.BLOCKED else None
        )
        return ResearchResult(run_id=run_id, status=run.status, refunded=refunded)

    # RunEventRepository

    async def append(
        self, run_id: UUID, lease_token: UUID, event: StageEvent | ToolEvent
    ) -> RunEvent:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"SELECT 1 FROM app.runs WHERE run_id = %s AND {HELD} FOR UPDATE",
                (run_id, lease_token),
            )
            if await cur.fetchone() is None:
                raise LeaseLostError
            cur = await conn.execute(
                "SELECT coalesce(max(seq) + 1, 0) FROM app.run_events WHERE run_id = %s",
                (run_id,),
            )
            seq_row = await cur.fetchone()
            assert seq_row is not None
            seq = int(seq_row[0])
            if isinstance(event, StageEvent):
                public = RunEvent(
                    run_id=run_id, seq=seq, type="stage", stage=event.stage
                )
            else:
                public = RunEvent(
                    run_id=run_id,
                    seq=seq,
                    type="tool",
                    tool=event.tool,
                    latency_ms=event.latency_ms,
                )
            await conn.execute(
                "INSERT INTO app.run_events (run_id, seq, event) VALUES (%s, %s, %s)",
                (run_id, seq, Jsonb(public.model_dump(mode="json"))),
            )
        return public

    async def list_events(self, run_id: UUID) -> list[RunEvent]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT event FROM app.run_events WHERE run_id = %s ORDER BY seq",
                (run_id,),
            )
            return [RunEvent.model_validate(r[0]) for r in await cur.fetchall()]


class PgEvidence:
    """EvidenceRepository. A separate class, because AuditLog.record has the same name."""

    def __init__(self, store: PgStore) -> None:
        self.pool = store.pool
        self.store = store

    async def record(
        self, run_id: UUID, lease_token: UUID, passage_ids: Collection[int]
    ) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"SELECT 1 FROM app.runs WHERE run_id = %s AND {HELD} FOR SHARE",
                (run_id, lease_token),
            )
            if await cur.fetchone() is None:
                raise LeaseLostError
            await conn.cursor().executemany(
                "INSERT INTO app.evidence_refs (run_id, passage_id) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                [(run_id, pid) for pid in sorted(set(passage_ids))],
            )

    async def resolve(
        self, run_id: UUID, passage_ids: Collection[int]
    ) -> dict[int, CitablePassage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"{PASSAGE_SQL} JOIN app.evidence_refs e ON e.passage_id = p.passage_id"
                f" WHERE e.run_id = %s AND p.passage_id = ANY(%s)",
                (run_id, list(passage_ids)),
            )
            return {r[0]: passage_from(r) for r in await cur.fetchall()}

    async def get_cited_passage(
        self, run_id: UUID, passage_id: int
    ) -> CitablePassage | None:
        result = await self.store.get_result(run_id)
        if result is None or passage_id not in {c.passage_id for c in result.citations}:
            return None
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"{PASSAGE_SQL} WHERE p.passage_id = %s", (passage_id,)
            )
            row = await cur.fetchone()
        return passage_from(row) if row else None
