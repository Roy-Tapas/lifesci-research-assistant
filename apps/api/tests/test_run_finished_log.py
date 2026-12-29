"""The api's "run finished" log line: status, mode, latency_ms and the run's total cost_usd.

No database: the stores are small fakes and gates G6/G7 are replaced by a fixed decision, because
only the log line is under test here (the gates have their own tests in test_runs.py)."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from api import service
from core.contracts import (
    Citation,
    DraftResult,
    ResearchResult,
    Run,
    RunLimits,
    RunStatus,
    UsageEvent,
)
from core.ports import Claim
from pydantic import HttpUrl

LIMITS = RunLimits(
    max_cost_usd=Decimal("0.5"), max_tokens=100000, max_turns=8, timeout_seconds=60
)


class FakeRuns:
    def __init__(self, start_cost: Decimal) -> None:
        self.total = start_cost

    async def renew(self, run_id: Any, token: Any) -> None: ...

    async def add_usage(
        self, run_id: Any, token: Any, tokens: int, cost: Decimal
    ) -> Run:
        self.total += cost
        return SimpleNamespace(est_cost_usd=self.total, tokens=tokens)  # type: ignore[return-value]

    async def update_status(self, run_id: Any, token: Any, result: Any) -> None: ...

    async def was_refunded(self, run_id: Any) -> bool:
        return True


class FakeEvents:
    async def list_events(self, run_id: Any) -> list[Any]:
        return []

    async def append(self, run_id: Any, token: Any, event: Any) -> Any:
        return event


class FakeSessions:
    async def load_agent_context(self, *a: Any) -> None:
        return None


class FakeEvidence:
    async def record(self, *a: Any) -> None: ...


class Orchestrator:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    async def run(self, *a: Any) -> AsyncIterator[Any]:
        yield UsageEvent(tokens=10, est_cost_usd=Decimal("0.03"))
        if self.fail:
            raise RuntimeError("boom")
        yield UsageEvent(tokens=10, est_cost_usd=Decimal("0.02"))
        yield DraftResult(answer="x")


def make(fail: bool, start_cost: str, started_at: datetime | None) -> tuple[Any, Claim]:
    run_id = uuid4()
    run = Run.model_construct(
        run_id=run_id, session_id=uuid4(), mode="baseline",
        est_cost_usd=Decimal(start_cost), started_at=started_at,
    )  # fmt: skip
    deps = SimpleNamespace(
        runs=FakeRuns(Decimal(start_cost)), run_events=FakeEvents(),
        sessions=FakeSessions(), evidence=FakeEvidence(), orchestrator=Orchestrator(fail),
        settings=SimpleNamespace(deadline_seconds=30, limits=LIMITS),
    )  # fmt: skip
    return deps, Claim(run=run, lease_token=uuid4(), question="q")


@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCEEDED, RunStatus.ABSTAINED, RunStatus.BLOCKED, RunStatus.FAILED],
)
@pytest.mark.asyncio
async def test_each_final_status_logs_mode_latency_and_total_cost(
    status: RunStatus, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    deps, claim = make(
        fail=status is RunStatus.FAILED,
        start_cost="0.10",  # an earlier attempt already cost this
        started_at=datetime.now(UTC) - timedelta(seconds=12),
    )

    async def fixed(deps: Any, run_id: Any, draft: Any) -> ResearchResult:
        if status is RunStatus.SUCCEEDED:
            cite = Citation(
                document_id="PMC1", passage_id=1, section="results",
                source_url=HttpUrl("https://europepmc.org/article/PMC/PMC1"), quote="q",
            )  # fmt: skip
            return ResearchResult(
                run_id=run_id, status=status, answer="A [P1].", citations=[cite]
            )
        answer = "fixed text" if status is RunStatus.ABSTAINED else None
        return ResearchResult(run_id=run_id, status=status, answer=answer)

    monkeypatch.setattr(service, "release_decision", fixed)
    with caplog.at_level(logging.INFO, logger="api.gates"):
        events = [e async for e in service.execute_run(deps, claim, "user")]
    assert events[-1].type == "final" and events[-1].result is not None
    assert events[-1].result.status is status
    lines = [r for r in caplog.records if r.getMessage() == "run finished"]
    assert len(lines) == 1
    line = lines[0]
    assert line.status == status.value  # type: ignore[attr-defined]
    assert line.mode == "baseline"  # type: ignore[attr-defined]
    assert 12_000 <= line.latency_ms < 20_000  # type: ignore[attr-defined]
    # earlier attempts 0.10 + this attempt's calls: the total, not the last call
    expected = 0.13 if status is RunStatus.FAILED else 0.15
    assert line.cost_usd == pytest.approx(expected)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_missing_started_at_logs_zero_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    deps, claim = make(fail=True, start_cost="0", started_at=None)
    with caplog.at_level(logging.INFO, logger="api.gates"):
        _ = [e async for e in service.execute_run(deps, claim, "user")]
    line = next(r for r in caplog.records if r.getMessage() == "run finished")
    assert line.latency_ms == 0  # type: ignore[attr-defined]


def test_elapsed_ms_is_never_negative() -> None:
    assert service.elapsed_ms(None) == 0
    assert 1900 <= service.elapsed_ms(datetime.now(UTC) - timedelta(seconds=2)) < 4000
    assert service.elapsed_ms(datetime.now(UTC) + timedelta(seconds=5)) == 0


def test_the_json_line_carries_only_label_safe_values() -> None:
    import json

    from core.logs import JsonFormatter

    rec = logging.LogRecord(
        "api.gates", logging.INFO, "f", 1, "run finished", None, None
    )
    rec.status, rec.mode, rec.latency_ms, rec.cost_usd = (
        "failed",
        "agentic",
        5400,
        0.0123,
    )
    out = json.loads(JsonFormatter("api").format(rec))
    assert out["event"] == "run finished" and out["service"] == "api"
    assert (
        out["mode"] == "agentic"
        and out["latency_ms"] == 5400
        and out["cost_usd"] == 0.0123
    )
