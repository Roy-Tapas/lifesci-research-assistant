"""Model Armor behind the Screener port (gates G5 and G7). ADR 0019.

One REST call per text: `sanitizeUserPrompt` for the question and `sanitizeModelResponse` for the
answer, against one template. Docs: https://docs.cloud.google.com/model-armor/sanitize-prompts-responses

The adapter fails closed. Only a complete, successful run of every filter with no match returns
True. A match returns False. Everything else (a timeout, an HTTP error, a token that cannot be
fetched, malformed JSON, a PARTIAL or FAILURE invocation, an error code, a skipped filter, text
over the size limit) raises ScreeningUnavailableError, which the service treats as a system error.
A match wins over a partial run: if any filter found something, the text is flagged.

The text screened is never logged, and neither is any part of a response.
"""

import logging
import re
from typing import Any, Literal

import httpx
from cloudauth import AccessTokenSource, TokenUnavailableError
from core.errors import ScreeningUnavailableError
from pydantic import BaseModel, ConfigDict, field_validator

log = logging.getLogger(__name__)

TEMPLATE_RE = re.compile(
    r"^projects/(?P<project>[a-z][a-z0-9-]{4,28}[a-z0-9])"
    r"/locations/(?P<location>[a-z0-9-]+)/templates/(?P<template>[A-Za-z0-9_-]{1,63})$"
)
# Model Armor accepts 65,536 tokens (about 262,144 characters) for the filters we use
# (https://docs.cloud.google.com/model-armor/quotas). Stay well under it: a longer text is
# refused here, so a filter is never silently skipped.
MAX_TEXT_CHARS = 100_000
CONNECT_TIMEOUT_SECONDS = 2.0
TOTAL_TIMEOUT_SECONDS = 6.0


class ModelArmorConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    template: str  # projects/P/locations/L/templates/T
    # Tests only: replaces https://modelarmor.<location>.rep.googleapis.com
    base_url: str | None = None

    @field_validator("template")
    @classmethod
    def template_is_a_resource_name(cls, value: str) -> str:
        if not TEMPLATE_RE.match(value):
            raise ValueError(
                "MODEL_ARMOR_TEMPLATE must look like "
                "projects/<project>/locations/<location>/templates/<template>"
            )
        return value

    @property
    def endpoint(self) -> str:
        match = TEMPLATE_RE.match(self.template)
        assert match is not None
        base = (
            self.base_url.rstrip("/")
            if self.base_url
            else f"https://modelarmor.{match['location']}.rep.googleapis.com"
        )
        return f"{base}/v1/{self.template}"


Direction = Literal["prompt", "response"]


def verdict_of(body: Any) -> bool:
    """True if the text passed, False if it was flagged. Anything unclear raises."""
    if not isinstance(body, dict):
        raise ScreeningUnavailableError
    result = body.get("sanitizationResult")
    if not isinstance(result, dict):
        raise ScreeningUnavailableError
    state = result.get("filterMatchState")
    if state == "MATCH_FOUND":
        return False  # a flag counts even when other filters did not finish
    if state != "NO_MATCH_FOUND":
        raise ScreeningUnavailableError
    if result.get("invocationResult") != "SUCCESS":  # PARTIAL, FAILURE or missing
        raise ScreeningUnavailableError
    metadata = result.get("sanitizationMetadata")
    if isinstance(metadata, dict) and metadata.get("errorCode") not in (None, 0, "0"):
        raise ScreeningUnavailableError
    filters = result.get("filterResults")
    if isinstance(filters, dict):
        for entry in filters.values():
            if _filter_not_run(entry):
                raise ScreeningUnavailableError
    return True


def _filter_not_run(entry: Any) -> bool:
    """A filter that reports it was skipped did not screen the text."""
    if not isinstance(entry, dict):
        return True
    for inner in entry.values():
        if isinstance(inner, dict):
            state = inner.get("executionState")
            if state is not None and state != "EXECUTION_SUCCESS":
                return True
            if inner.get("matchState") == "MATCH_FOUND":
                return False
    return False


class ModelArmorScreener:
    def __init__(
        self,
        config: ModelArmorConfig,
        tokens: AccessTokenSource | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._tokens = tokens or AccessTokenSource()
        self._http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(
                TOTAL_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS
            )
        )

    async def screen_prompt(self, text: str) -> bool:
        return await self._screen("prompt", text)

    async def screen_response(self, text: str) -> bool:
        return await self._screen("response", text)

    async def _screen(self, direction: Direction, text: str) -> bool:
        if not text.strip() or len(text) > MAX_TEXT_CHARS:
            log.warning("screening refused: text empty or over the size limit")
            raise ScreeningUnavailableError
        method = (
            "sanitizeUserPrompt" if direction == "prompt" else "sanitizeModelResponse"
        )
        field = "userPromptData" if direction == "prompt" else "modelResponseData"
        try:
            token = await self._tokens.async_token()
            response = await self._http.post(
                f"{self._config.endpoint}:{method}",
                json={field: {"text": text}},
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            body = response.json()
        except TokenUnavailableError:
            log.error("screening unavailable: no access token")
            raise ScreeningUnavailableError from None
        except httpx.TimeoutException:
            log.error("screening unavailable: timeout")
            raise ScreeningUnavailableError from None
        except httpx.HTTPStatusError as error:
            log.error(
                "screening unavailable: HTTP %s", error.response.status_code
            )  # status only, never the body
            raise ScreeningUnavailableError from None
        except (httpx.HTTPError, ValueError):
            log.error("screening unavailable: unreadable answer")
            raise ScreeningUnavailableError from None
        try:
            return verdict_of(body)
        except ScreeningUnavailableError:
            log.error("screening unavailable: incomplete verdict")
            raise
