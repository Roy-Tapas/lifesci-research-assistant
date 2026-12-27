"""The ports the API runs on, bundled. Routes and gates see these Protocols, never an adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from core.ports import (
    AgentOrchestrator,
    AuditLog,
    EvidenceRepository,
    LinkRepository,
    QuotaRepository,
    RetentionJob,
    RunEventRepository,
    RunRepository,
    RunSweeper,
    Screener,
    SessionRepository,
    UserRepository,
)

from api.settings import Settings


@dataclass
class Deps:
    settings: Settings
    users: UserRepository
    links: LinkRepository
    sessions: SessionRepository
    quota: QuotaRepository
    runs: RunRepository
    run_events: RunEventRepository
    evidence: EvidenceRepository
    audit: AuditLog
    screener: Screener
    orchestrator: AgentOrchestrator
    sweeper: RunSweeper
    retention: RetentionJob
    ready: Callable[[], Awaitable[bool]]
