"""Gate G1: who is asking (ADR 0019).

The UI sends a signed assertion in X-Visitor-Assertion, valid for 60 seconds: the visitor id, a
keyed hash of the visitor's network, the recruiter link if there is one, and when the Turnstile check
expires. The API verifies it with the shared key, accepts each assertion once, and requires a
current human check unless the caller holds a link. The user is `v_<visitor id>`.

With API_LOCAL_IDENTITY=1 (never on Cloud Run) the old test headers X-Local-User-Sub and
X-Local-User-Email are accepted when there is no assertion, for scripts and tests. The
x-goog-authenticated-user-* headers and any user ID in the body or query are ignored.
Nothing here logs a header, a key or an assertion.
"""

import time
from uuid import UUID

from core.visitor import user_id_of, verify_assertion
from fastapi import Request
from pydantic import BaseModel, Field

from api.deps import Deps
from api.errors import human_check_required, unauthenticated

ASSERTION_HEADER = "X-Visitor-Assertion"
SUB_HEADER = "X-Local-User-Sub"
EMAIL_HEADER = "X-Local-User-Email"
MAX_SUB = 255


class AuthenticatedUser(BaseModel):
    user_id: str = Field(min_length=1)  # `v_<visitor id>`, or the local test sub
    email: str | None = (
        None  # the local test identity only; display and audit, never identifies
    )
    network_hash: str | None = None  # public pool only
    link_id: UUID | None = None  # a recruiter link, if the caller holds one


class ReplayCache:
    """Remembers the ids of assertions already accepted until they expire, so each is used once.

    Per API instance, in memory. The limits that bound abuse live in the database; this stops a
    captured assertion being used again within its 60 seconds on the same instance. If it ever
    fills with live entries it refuses new ones rather than forgetting old ones."""

    def __init__(self, max_entries: int = 100_000) -> None:
        self._seen: dict[str, int] = {}
        self._max = max_entries
        self._next_prune = 0

    def first_use(self, jti: str, expires: int, now: int) -> bool:
        if now >= self._next_prune:
            self._seen = {k: v for k, v in self._seen.items() if v > now}
            self._next_prune = now + 30
        if jti in self._seen or len(self._seen) >= self._max:
            return False
        self._seen[jti] = expires
        return True


def local_identity(sub: str | None, email: str | None) -> AuthenticatedUser | None:
    """Return the user for the headers, or None if they do not name one."""
    sub = (sub or "").strip()
    if not sub or len(sub) > MAX_SUB:
        return None
    return AuthenticatedUser(
        user_id=sub, email=(email or "").strip() or f"{sub}@local.invalid"
    )


async def authenticate(request: Request, *, need_human: bool) -> AuthenticatedUser:
    """Verify the caller. Raises 401 (unauthenticated) or 403 (human check missing)."""
    deps: Deps = request.app.state.deps
    settings = deps.settings
    now = int(time.time())
    token = request.headers.get(ASSERTION_HEADER)
    user: AuthenticatedUser | None = None
    if token:
        assertion = verify_assertion(token, settings.signing_key, now)
        replay: ReplayCache = request.app.state.replay
        if assertion is not None and replay.first_use(
            assertion.jti, assertion.exp, now
        ):
            if (
                need_human
                and settings.require_human
                and assertion.link is None
                and (assertion.human_until or 0) <= now
            ):
                raise human_check_required()
            user = AuthenticatedUser(
                user_id=user_id_of(assertion.vid),
                network_hash=None if assertion.link else assertion.net,
                link_id=assertion.link,
            )
    elif settings.local_identity:
        user = local_identity(
            request.headers.get(SUB_HEADER), request.headers.get(EMAIL_HEADER)
        )
    if user is None:
        await deps.audit.record("authentication_failed")
        raise unauthenticated()
    await deps.users.upsert(user.user_id, user.email)
    return user


async def get_user(request: Request) -> AuthenticatedUser:
    """FastAPI dependency for every /v1 route. Runs before any parameter or body validation."""
    return await authenticate(request, need_human=True)


async def get_visitor(request: Request) -> AuthenticatedUser:
    """Like get_user, for redeeming a recruiter link: the caller has no human check yet."""
    return await authenticate(request, need_human=False)
