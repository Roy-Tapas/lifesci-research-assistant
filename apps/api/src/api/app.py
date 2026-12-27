"""The FastAPI app: routes for docs/api.md. Gates run in the order of docs/architecture/sequences.md.

G1 is a dependency, so it runs before parameter or body validation. Message bodies are parsed by
hand for the same reason: 401, 404 and 429 (kill switch) must come before 422.
"""

import asyncio
import hashlib
import hmac
import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
import uvicorn
from cloudauth import AccessTokenSource, id_token_auth
from core.contracts import (
    Allowance,
    CitablePassage,
    CreateSessionResponse,
    MessageAccepted,
    RetentionResult,
    SessionResponse,
    SweepResult,
)
from core.errors import KillSwitchEngagedError
from core.logs import bind_run_id, configure_logging
from core.ports import Screener
from fastapi import Depends, FastAPI, Header, Request, Response
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, ValidationError
from sse_starlette.sse import EventSourceResponse

from api import errors, service
from api.adapters.agent_http import HttpAgentOrchestrator
from api.adapters.model_armor import ModelArmorConfig, ModelArmorScreener
from api.adapters.postgres import PgEvidence, PgStore
from api.adapters.screener import LocalStubScreener
from api.deps import Deps
from api.events import parse_last_event_id, sse_stream
from api.identity import AuthenticatedUser, ReplayCache, get_user, get_visitor
from api.settings import Settings, load_settings

User = Annotated[AuthenticatedUser, Depends(get_user)]
Visitor = Annotated[AuthenticatedUser, Depends(get_visitor)]

# A recruiter key is `<link id>.<secret>`: a UUID and url-safe base64 text, never in a URL path.
LINK_KEY = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.([A-Za-z0-9_-]{20,128})$"
)
MAX_REDEEM_BODY = 512
# 2000 characters, each escaped as a surrogate pair (12 bytes), are 24 KB: 32 KiB leaves room for the
# other fields and nothing more. A request body is never read past this.
MAX_MESSAGE_BODY = 32 * 1024


async def read_limited(request: Request, limit: int) -> bytes | None:
    """The request body, or None if it is longer than `limit`. Stops reading at the limit, so a
    huge body (with or without a Content-Length) is never held in memory."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


class RedeemRequest(BaseModel):
    key: str = Field(max_length=300)


class RedeemResponse(BaseModel):
    link_id: UUID


def get_deps(request: Request) -> Deps:
    deps: Deps = request.app.state.deps
    return deps


def create_app(deps: Deps, pool: AsyncConnectionPool | None = None) -> FastAPI:
    """Build the app. If pool is given, the app opens and closes it."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if pool is not None:
            # Do not wait for the database: a slow or unreachable database must not fail the
            # startup probe. `/readyz` reports it; requests wait for a connection themselves.
            await pool.open(wait=False)
        try:
            yield
        finally:
            if pool is not None:
                await pool.close()

    app = FastAPI(title="LifeSci Research Intelligence API", lifespan=lifespan)
    app.state.deps = deps
    app.state.replay = ReplayCache()
    errors.install(app)

    # /healthz and /readyz are for compose and Cloud Run's own probes. Cloud Run answers some
    # paths ending in "z" itself and never forwards them when called through a run.app address,
    # so /health and /ready are the paths to call from outside (smoke test, operators).
    @app.get("/healthz")
    @app.get("/health")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    @app.get("/ready")
    async def readyz(response: Response) -> dict[str, str]:
        if await deps.ready():
            return {"status": "ready"}
        response.status_code = 503
        return {"status": "not ready"}

    @app.post("/v1/sessions", status_code=201)
    async def create_session(user: User) -> CreateSessionResponse:
        return await deps.sessions.create(user.user_id)

    @app.get("/v1/sessions/latest")
    async def latest_session(visitor: Visitor) -> SessionResponse:
        """The caller's newest session with its messages, for a page that was reloaded or lost its
        connection. Needs no human check (it shows only the caller's own data, like the allowance).
        Declared before the {session_id} route so "latest" is never read as an id."""
        loaded = await deps.sessions.latest(
            visitor.user_id, deps.settings.latest_session_seconds
        )
        if loaded is None:
            raise errors.not_found()
        return SessionResponse(
            session_id=loaded.session_id,
            created_at=loaded.created_at,
            messages=loaded.messages,
        )

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: UUID, user: User) -> SessionResponse:
        loaded = await deps.sessions.load(session_id, user.user_id)
        if loaded is None:
            await deps.audit.record(
                "ownership_denied", user.user_id, session_id=session_id
            )
            raise errors.not_found()
        return SessionResponse(
            session_id=loaded.session_id,
            created_at=loaded.created_at,
            messages=loaded.messages,
        )

    @app.post("/v1/sessions/{session_id}/messages", status_code=202)
    async def post_message(
        session_id: UUID, request: Request, user: User
    ) -> MessageAccepted:
        body = await read_limited(request, MAX_MESSAGE_BODY)
        if body is None:
            raise errors.too_large()
        return await service.submit_message(
            deps,
            user.user_id,
            session_id,
            body,
            link_id=user.link_id,
            network_hash=user.network_hash,
        )

    @app.get("/v1/allowance")
    async def allowance(visitor: Visitor) -> Allowance:
        """What this caller may still ask today. Needs no human check: it shows only the
        caller's own counts and whether the demo is open."""
        return await deps.quota.allowance(
            visitor.user_id,
            link_id=visitor.link_id,
            network_hash=visitor.network_hash,
        )

    def require_admin(request: Request) -> None:
        """Sweep and retention: off unless API_ADMIN_TOKEN is set, then a bearer token."""
        token = deps.settings.admin_token
        if token is None:
            raise errors.not_found()
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {token.get_secret_value()}"
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise errors.unauthenticated()

    @app.post("/v1/admin/sweep")
    async def admin_sweep(request: Request) -> SweepResult:
        require_admin(request)
        return await deps.sweeper.sweep_abandoned()

    @app.post("/v1/admin/retention")
    async def admin_retention(request: Request) -> RetentionResult:
        require_admin(request)
        return await deps.retention.purge_expired()

    @app.post("/v1/links/redeem")
    async def redeem_link(request: Request, visitor: Visitor) -> RedeemResponse:
        """Check a recruiter key. A wrong, forged or unknown key is a plain 404; expired and
        revoked are told apart only when the secret is right."""
        raw = await read_limited(request, MAX_REDEEM_BODY)
        try:
            if raw is None:
                raise ValueError
            key = LINK_KEY.match(RedeemRequest.model_validate_json(raw).key)
        except (ValidationError, ValueError):
            key = None
        if key is None:
            await deps.audit.record("link_redeem_failed", visitor.user_id)
            raise errors.not_found()
        link_id = UUID(key.group(1))
        verdict = await deps.links.redeem_link(
            link_id, hashlib.sha256(key.group(2).encode("ascii")).hexdigest()
        )
        if verdict == "unknown":
            await deps.audit.record("link_redeem_failed", visitor.user_id)
            raise errors.not_found()
        if verdict != "ok":
            raise errors.link_not_usable(f"link_{verdict}")
        return RedeemResponse(link_id=link_id)

    @app.get("/v1/runs/{run_id}/events")
    async def run_events(
        run_id: UUID,
        user: User,
        last_event_id: Annotated[str | None, Header()] = None,
    ) -> EventSourceResponse:
        await service.require_run(deps, user.user_id, run_id)  # G2
        bind_run_id(run_id)
        await service.require_kill_switch_off(deps)  # G3
        try:
            claim = await deps.runs.claim(run_id)  # G3 again; None means do not execute
        except KillSwitchEngagedError:
            raise errors.kill_switch() from None
        events = service.stream_run(
            deps, run_id, user.user_id, claim, parse_last_event_id(last_event_id)
        )
        return EventSourceResponse(sse_stream(events))

    @app.get("/v1/runs/{run_id}/passages/{passage_id}")
    async def get_passage(run_id: UUID, passage_id: int, user: User) -> CitablePassage:
        await service.require_run(deps, user.user_id, run_id)
        passage = await deps.evidence.get_cited_passage(run_id, passage_id)
        if passage is None:
            raise errors.not_found()
        return passage

    return app


def build_screener(settings: Settings) -> Screener:
    """Model Armor when a template is set, which is always the case on Cloud Run (the settings
    refuse to load otherwise). The local stand-in is only for local runs."""
    if settings.model_armor_template:
        return ModelArmorScreener(
            ModelArmorConfig(
                template=settings.model_armor_template,
                base_url=settings.model_armor_base_url,
            ),
            tokens=AccessTokenSource(),
        )
    if settings.on_cloud_run:  # unreachable through Settings; kept as a second guard
        raise RuntimeError("the local screening stand-in must not run on Cloud Run")
    return LocalStubScreener()


def build_app() -> FastAPI:
    """Production wiring from the environment."""
    settings = load_settings()
    pool = AsyncConnectionPool(
        settings.database_url.get_secret_value(), open=False, min_size=1, max_size=10
    )
    store = PgStore(
        pool,
        limit_overrides=settings.limit_overrides(),
        lease_seconds=settings.lease_seconds,
        max_attempts=settings.max_attempts,
    )
    client = httpx.AsyncClient(
        base_url=settings.agent_url,
        timeout=httpx.Timeout(None, connect=5),
        auth=id_token_auth(settings.agent_url),  # Cloud Run IAM: None outside Cloud Run
    )
    deps = Deps(
        settings=settings,
        users=store,
        links=store,
        sessions=store,
        sweeper=store,
        retention=store,
        quota=store,
        runs=store,
        run_events=store,
        evidence=PgEvidence(store),
        audit=store,
        screener=build_screener(settings),
        orchestrator=HttpAgentOrchestrator(client),
        ready=store.ready,
    )
    return create_app(deps, pool)


def main() -> None:
    if (
        sys.platform == "win32"
    ):  # psycopg's async mode cannot use the default Proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    app = build_app()
    settings = app.state.deps.settings
    configure_logging("api", cloud=settings.on_cloud_run)
    # loop="none": uvicorn's own loop factory would ignore the policy and use Proactor on Windows.
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        loop="none",
        access_log=not settings.on_cloud_run,  # the access line holds the client address
    )
