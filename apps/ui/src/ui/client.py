"""The UI's only door to the system: the API over HTTP. No database, model or business logic here."""

import time
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import Literal

import httpx
from cloudauth import id_token_auth
from core.contracts import (
    Allowance,
    CreateSessionResponse,
    MessageAccepted,
    MessageRequest,
    RunEvent,
    SessionResponse,
)
from core.visitor import make_assertion
from pydantic import BaseModel, ValidationError

from ui.identity import Visitor
from ui.settings import UiSettings
from ui.sse import iter_events

ASSERTION_HEADER = "X-Visitor-Assertion"

# No call waits forever. A plain call (a session, a question, the allowance) may take a cold start
# of the API plus the safety check; a stream may be quiet between events for a while (the API sends
# a ping every few seconds, so a longer silence means the connection is dead). The whole run has its
# own deadline in the page handler (ui.app.RUN_DEADLINE).
CALL_TIMEOUT_S = 90.0
STREAM_QUIET_S = 90.0

FailureKind = Literal[
    "quota",
    "kill_switch",
    "screening_unavailable",
    "validation",
    "conflict",
    "unauthenticated",
    "human_check",
    "link_unavailable",
    "not_found",
    "network",
    "timeout",
    "other",
]

_CODES: dict[str, FailureKind] = {
    "quota_exceeded": "quota",
    "visitor_limit": "quota",
    "network_limit": "quota",
    "pool_limit": "quota",
    "link_limit": "quota",
    "spend_cap": "quota",
    "kill_switch": "kill_switch",
    "screening_unavailable": "screening_unavailable",
    "validation_error": "validation",
    "idempotency_conflict": "conflict",
    "unauthenticated": "unauthenticated",
    "human_check_required": "human_check",
    "link_unavailable": "link_unavailable",
    "link_expired": "link_unavailable",
    "link_revoked": "link_unavailable",
    "not_found": "not_found",
}
_STATUS: dict[int, FailureKind] = {
    401: "unauthenticated",
    404: "not_found",
    409: "conflict",
    422: "validation",
    503: "screening_unavailable",
}


class ApiFailure(Exception):
    def __init__(
        self, kind: FailureKind, status: int | None = None, code: str | None = None
    ) -> None:
        super().__init__(kind)
        self.kind: FailureKind = kind
        self.status = status
        self.code = code  # the API's reason code: picks the wording, never shown


def failure_from_response(response: httpx.Response) -> ApiFailure:
    """Map an error response to a failure, by the API's `detail.code`, else by status."""
    code: object = None
    try:
        body = response.json()
        detail = body.get("detail") if isinstance(body, dict) else None
        code = detail.get("code") if isinstance(detail, dict) else None
    except ValueError:
        pass
    known = code if isinstance(code, str) else None
    if known in _CODES:
        return ApiFailure(_CODES[known], response.status_code, known)
    return ApiFailure(
        _STATUS.get(response.status_code, "other"), response.status_code, known
    )


class RedeemResponse(BaseModel):
    link_id: uuid.UUID


class ApiClient:
    def __init__(
        self,
        settings: UiSettings,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = settings.signing_key
        self._clock = clock
        self._http = http or httpx.AsyncClient(
            base_url=settings.api_url,
            timeout=httpx.Timeout(CALL_TIMEOUT_S, connect=5),
            auth=id_token_auth(
                settings.api_url
            ),  # Cloud Run IAM: None outside Cloud Run
        )

    def _headers(self, visitor: Visitor) -> dict[str, str]:
        """A fresh 60-second assertion for one call (ADR 0019, G1). Never logged."""
        return {
            ASSERTION_HEADER: make_assertion(
                self._key,
                visitor_id=visitor.visitor_id,
                now=int(self._clock()),
                network_hash=visitor.network_hash,
                link_id=visitor.link_id,
                human_until=visitor.human_until,
            )
        }

    async def create_session(self, visitor: Visitor) -> uuid.UUID:
        response = await self._send(visitor, "POST", "/v1/sessions")
        return self._parse(CreateSessionResponse, response).session_id

    async def allowance(self, visitor: Visitor) -> Allowance:
        """What the visitor may still ask today (GET /v1/allowance)."""
        response = await self._send(visitor, "GET", "/v1/allowance")
        return self._parse(Allowance, response)

    async def latest_session(self, visitor: Visitor) -> SessionResponse | None:
        """The visitor's newest session with its messages (GET /v1/sessions/latest), or None if
        there is none or it has gone quiet. Lets a reloaded page show what it lost track of."""
        try:
            response = await self._send(visitor, "GET", "/v1/sessions/latest")
        except ApiFailure as failure:
            if failure.kind == "not_found":
                return None
            raise
        return self._parse(SessionResponse, response)

    async def redeem_link(self, visitor: Visitor, key: str) -> uuid.UUID:
        """Ask the API whether a recruiter key is good. Raises ApiFailure if it is not."""
        response = await self._send(
            visitor, "POST", "/v1/links/redeem", json={"key": key}
        )
        return self._parse(RedeemResponse, response).link_id

    async def post_message(
        self,
        visitor: Visitor,
        session_id: uuid.UUID,
        content: str,
        mode: Literal["baseline", "agentic"],
    ) -> MessageAccepted:
        """Submit a question with a fresh idempotency key."""
        try:
            body = MessageRequest(
                content=content, mode=mode, idempotency_key=uuid.uuid4().hex
            )
        except ValidationError:
            raise ApiFailure("validation") from None
        response = await self._send(
            visitor,
            "POST",
            f"/v1/sessions/{session_id}/messages",
            json=body.model_dump(),
        )
        return self._parse(MessageAccepted, response)

    async def stream_events(
        self, visitor: Visitor, run_id: uuid.UUID
    ) -> AsyncGenerator[RunEvent, None]:
        try:
            async with self._http.stream(
                "GET",
                f"/v1/runs/{run_id}/events",
                headers=self._headers(visitor),
                timeout=httpx.Timeout(STREAM_QUIET_S, connect=5),
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise failure_from_response(response)
                async for event in iter_events(response.aiter_text()):
                    yield event
        except httpx.ConnectTimeout:  # never connected: nothing was sent
            raise ApiFailure("network") from None
        except httpx.TimeoutException:
            raise ApiFailure("timeout") from None
        except httpx.HTTPError:
            raise ApiFailure("network") from None

    async def _send(
        self, visitor: Visitor, method: str, path: str, **kwargs: object
    ) -> httpx.Response:
        try:
            response = await self._http.request(
                method,
                path,
                headers=self._headers(visitor),
                **kwargs,  # type: ignore[arg-type]
            )
        except httpx.ConnectTimeout:  # never connected: nothing was sent
            raise ApiFailure("network") from None
        except httpx.TimeoutException:
            raise ApiFailure("timeout") from None
        except httpx.HTTPError:
            raise ApiFailure("network") from None
        if response.status_code >= 400:
            raise failure_from_response(response)
        return response

    @staticmethod
    def _parse[T: BaseModel](model: type[T], response: httpx.Response) -> T:
        try:
            return model.model_validate_json(response.content)
        except ValidationError:
            raise ApiFailure("other", response.status_code) from None
