"""Tokens from the Cloud Run metadata server (see README). Nothing here logs or returns a token's
content except to the caller that asked for it."""

import asyncio
import os
import threading
import time
from collections.abc import AsyncGenerator, Callable, Generator, Mapping

import httpx

METADATA_HOST_ENV = "GCE_METADATA_HOST"  # the variable Google's own libraries read
DEFAULT_METADATA_HOST = "metadata.google.internal"
METADATA_TIMEOUT_SECONDS = 3.0
REFRESH_MARGIN_SECONDS = 60.0
ID_TOKEN_LIFETIME_SECONDS = 3000.0  # Google ID tokens last an hour; refresh early

Fetch = Callable[[str, Mapping[str, str]], httpx.Response]


class TokenUnavailableError(Exception):
    """No token could be obtained. The message never contains response text."""


def metadata_base(env: Mapping[str, str] | None = None) -> str:
    host = (env if env is not None else os.environ).get(
        METADATA_HOST_ENV
    ) or DEFAULT_METADATA_HOST
    return f"http://{host}/computeMetadata/v1/instance/service-accounts/default"


def _default_fetch(url: str, params: Mapping[str, str]) -> httpx.Response:
    return httpx.get(
        url,
        params=dict(params),
        headers={"Metadata-Flavor": "Google"},
        timeout=METADATA_TIMEOUT_SECONDS,
    )


class _Cached:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._value = ""
        self._expires_at = 0.0

    def _get(self, load: Callable[[], tuple[str, float]]) -> str:
        with self._lock:
            now = self._clock()
            if not self._value or now >= self._expires_at - REFRESH_MARGIN_SECONDS:
                self._value, lifetime = load()
                self._expires_at = now + lifetime
            return self._value


class IdTokenSource(_Cached):
    """An ID token for one audience (the URL of the Cloud Run service being called)."""

    def __init__(
        self,
        audience: str,
        *,
        fetch: Fetch = _default_fetch,
        clock: Callable[[], float] = time.monotonic,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(clock)
        # Cloud Run service URLs are always https. An http address (the local fakes of
        # deploy/cloud-check) is asked for in its https form, which is harmless: the audience is
        # only the name the token is made out to.
        if audience.startswith("http://"):
            audience = "https://" + audience.removeprefix("http://")
        if not audience.startswith("https://"):
            raise ValueError("the audience must be the URL of the service")
        self._audience = audience
        self._fetch = fetch
        self._url = metadata_base(env) + "/identity"

    def token(self) -> str:
        return self._get(self._load)

    def _load(self) -> tuple[str, float]:
        try:
            response = self._fetch(
                self._url, {"audience": self._audience, "format": "full"}
            )
            response.raise_for_status()
        except httpx.HTTPError:
            raise TokenUnavailableError("ID token unavailable") from None
        token = response.text.strip()
        if token.count(".") != 2:
            raise TokenUnavailableError("ID token unavailable")
        return token, ID_TOKEN_LIFETIME_SECONDS


class AccessTokenSource(_Cached):
    """An OAuth access token for Google APIs, for the service's own service account."""

    def __init__(
        self,
        *,
        fetch: Fetch = _default_fetch,
        clock: Callable[[], float] = time.monotonic,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(clock)
        self._fetch = fetch
        self._url = metadata_base(env) + "/token"

    def token(self) -> str:
        return self._get(self._load)

    def _load(self) -> tuple[str, float]:
        try:
            response = self._fetch(self._url, {})
            response.raise_for_status()
            body = response.json()
            token = str(body["access_token"])
            lifetime = float(body["expires_in"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise TokenUnavailableError("access token unavailable") from None
        if not token:
            raise TokenUnavailableError("access token unavailable")
        return token, lifetime

    async def async_token(self) -> str:
        return await asyncio.to_thread(self.token)


class IdTokenAuth(httpx.Auth):
    """Adds `Authorization: Bearer <ID token>` so Cloud Run IAM accepts the call."""

    def __init__(self, source: IdTokenSource) -> None:
        self._source = source

    def sync_auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._source.token()}"
        yield request

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        token = await asyncio.to_thread(self._source.token)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


def on_cloud_run(env: Mapping[str, str] | None = None) -> bool:
    return bool((env if env is not None else os.environ).get("K_SERVICE"))


def id_token_auth(
    audience: str, env: Mapping[str, str] | None = None
) -> IdTokenAuth | None:
    """Auth for calls to another Cloud Run service, or None when not running on Cloud Run."""
    if not on_cloud_run(env):
        return None
    return IdTokenAuth(IdTokenSource(audience, env=env))
