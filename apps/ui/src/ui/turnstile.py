"""Cloudflare Turnstile: the server-side check of the token the widget produced (ADR 0019).

Fails closed: any error, timeout, bad answer or empty token is "not human". The visitor's address is
not sent to Cloudflare by us (the widget in the visitor's browser talks to Cloudflare itself).
The token and the secret are never logged; only the reason code (VerifyResult.reason) may be.
"""

import re
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MAX_TOKEN_CHARS = 2048
# Cloudflare's published test keys: the site key shows a widget that always passes, and its secret
# accepts any token. For tests and local trials only; real keys come from the Cloudflare dashboard.
TEST_SITE_KEY_PASS = "1x00000000000000000000AA"
TEST_SECRET_PASS = "1x0000000000000000000000000000000AA"
TEST_SECRET_FAIL = "2x0000000000000000000000000000000AA"


_CODE = re.compile(r"^[a-z0-9-]{1,40}$")


class VerifyResult(BaseModel):
    """The outcome of a check. `reason` is a short code, never the token or the secret: "ok", one
    of ours ("empty-token", "token-too-long", "unreachable", "bad-response", "rejected") or the first
    error code Cloudflare gave (for example "invalid-input-secret" or "timeout-or-duplicate")."""

    model_config = ConfigDict(frozen=True)
    passed: bool
    reason: str


class HumanVerifier(Protocol):
    async def verify(self, token: str) -> VerifyResult: ...


class CloudflareVerifier:
    def __init__(
        self,
        secret: str,
        http: httpx.AsyncClient | None = None,
        url: str = SITEVERIFY_URL,
    ) -> None:
        self._secret = secret
        self._url = url
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(5.0))

    async def verify(self, token: str) -> VerifyResult:
        """Hostname and action are deliberately not compared with anything: the widget's allowed
        hostnames are set in the Cloudflare dashboard, and Cloudflare refuses a token minted for
        another site key or secret."""
        if not token:
            return VerifyResult(passed=False, reason="empty-token")
        if len(token) > MAX_TOKEN_CHARS:
            return VerifyResult(passed=False, reason="token-too-long")
        try:
            response = await self._http.post(
                self._url, data={"secret": self._secret, "response": token}
            )
            body = response.json()
        except httpx.HTTPError:
            return VerifyResult(passed=False, reason="unreachable")
        except ValueError:
            return VerifyResult(passed=False, reason="bad-response")
        if response.status_code != 200 or not isinstance(body, dict):
            return VerifyResult(passed=False, reason="bad-response")
        if body.get("success") is True:
            return VerifyResult(passed=True, reason="ok")
        codes = body.get("error-codes")
        first = codes[0] if isinstance(codes, list) and codes else None
        if isinstance(first, str) and _CODE.match(first):
            return VerifyResult(passed=False, reason=first)
        return VerifyResult(passed=False, reason="rejected")
