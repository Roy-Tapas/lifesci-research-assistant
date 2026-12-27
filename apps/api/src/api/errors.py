"""API errors. Every error body is {"detail": {"code": ...}}: no message text, no input echoed."""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def unauthenticated() -> ApiError:
    return ApiError(401, "unauthenticated")


def link_not_usable(code: str) -> ApiError:
    """A recruiter link whose secret is right but which has expired or been revoked."""
    return ApiError(410, code)


def human_check_required() -> ApiError:
    return ApiError(403, "human_check_required")


def not_found() -> ApiError:
    return ApiError(404, "not_found")


def kill_switch() -> ApiError:
    log.warning(
        "question refused", extra={"code": "kill_switch"}
    )  # an alert watches this
    return ApiError(429, "kill_switch")


def refused(code: str) -> ApiError:
    """A G3 refusal: 429 with the refusal's own code (see core.errors)."""
    log.warning(
        "question refused", extra={"code": code}
    )  # an alert watches the cap codes
    return ApiError(429, code)


def too_large() -> ApiError:
    return ApiError(413, "too_large")


def validation_error() -> ApiError:
    return ApiError(422, "validation_error")


def mode_not_available() -> ApiError:
    return ApiError(422, "mode_not_available")


def idempotency_conflict() -> ApiError:
    return ApiError(409, "idempotency_conflict")


def screening_unavailable() -> ApiError:
    return ApiError(503, "screening_unavailable")


async def handle_api_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        status_code=exc.status_code, content={"detail": {"code": exc.code}}
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, handle_api_error)
