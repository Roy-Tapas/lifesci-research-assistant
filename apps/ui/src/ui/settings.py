"""UI settings, read from the environment.

Local mode (the default off Cloud Run) needs no keys and no Turnstile: the cookie, the assertion
key and the network key fall back to values made at start-up or to the public development key, and
the API accepts that only with its own local test identity. Local mode is refused on Cloud Run.
Everywhere else (production) the keys and the Turnstile keys are required, and the service does not
start without them.
"""

import os
import secrets
from collections.abc import Mapping

from core.visitor import DEV_ASSERTION_KEY, MIN_KEY_CHARS
from pydantic import BaseModel, Field, SecretStr, model_validator

DEFAULT_API_URL = "http://127.0.0.1:8000"


class UiSettings(BaseModel):
    api_url: str = DEFAULT_API_URL
    host: str = "127.0.0.1"
    port: int = Field(default=7860, ge=1, le=65535)
    local_mode: bool = True
    on_cloud_run: bool = False
    # Signs the 60-second assertions; the API holds the same key (VISITOR_ASSERTION_KEY).
    assertion_key: SecretStr | None = None
    # Signs the cookies and keys the network hash (UI_SECRET). Never leaves the UI service.
    cookie_secret: SecretStr | None = None
    turnstile_site_key: str | None = None
    turnstile_secret: SecretStr | None = None
    # How many proxies in front of the UI append to X-Forwarded-For (0: use the socket address).
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)

    @model_validator(mode="after")
    def local_mode_is_not_for_cloud_run(self) -> "UiSettings":
        if self.local_mode and self.on_cloud_run:
            raise ValueError("local mode must not be enabled on Cloud Run")
        return self

    @model_validator(mode="after")
    def production_needs_its_keys(self) -> "UiSettings":
        if self.local_mode:
            return self
        for name, value in (
            ("VISITOR_ASSERTION_KEY", self.assertion_key),
            ("UI_SECRET", self.cookie_secret),
        ):
            if value is None or len(value.get_secret_value()) < MIN_KEY_CHARS:
                raise ValueError(
                    f"{name} of at least {MIN_KEY_CHARS} characters is required"
                )
        if (
            self.assertion_key
            and self.assertion_key.get_secret_value() == DEV_ASSERTION_KEY
        ):
            raise ValueError("the development assertion key is for local mode only")
        if not self.turnstile_site_key or self.turnstile_secret is None:
            raise ValueError("TURNSTILE_SITE_KEY and TURNSTILE_SECRET are required")
        return self

    @property
    def require_human(self) -> bool:
        return not self.local_mode

    @property
    def cookie_secure(self) -> bool:
        return not self.local_mode

    @property
    def signing_key(self) -> str:
        return (
            self.assertion_key.get_secret_value()
            if self.assertion_key
            else DEV_ASSERTION_KEY
        )

    @property
    def cookie_key(self) -> str:
        """The cookie and network-hash secret. In local mode without one, a fresh random key per
        process, so local cookies stop working when the UI restarts."""
        if self.cookie_secret:
            return self.cookie_secret.get_secret_value()
        return _PROCESS_KEY


_PROCESS_KEY = secrets.token_hex(32)


def _secret(env: Mapping[str, str], name: str) -> SecretStr | None:
    value = env.get(name, "").strip()
    return SecretStr(value) if value else None


def load_ui_settings(env: Mapping[str, str] | None = None) -> UiSettings:
    """Read API_URL, UI_HOST, UI_PORT, UI_LOCAL_MODE, K_SERVICE, VISITOR_ASSERTION_KEY, UI_SECRET,
    TURNSTILE_SITE_KEY, TURNSTILE_SECRET and UI_TRUSTED_PROXY_HOPS.

    UI_LOCAL_MODE=1 or 0 is explicit. When unset, the UI is in local mode unless it runs on Cloud
    Run (K_SERVICE set), where unset means production and the keys are required."""
    env = os.environ if env is None else env
    on_cloud_run = bool(env.get("K_SERVICE"))
    explicit = env.get("UI_LOCAL_MODE", "").strip()
    local = (explicit == "1") if explicit else not on_cloud_run
    return UiSettings(
        api_url=env.get("API_URL") or DEFAULT_API_URL,
        host=env.get("UI_HOST") or "127.0.0.1",
        port=int(env.get("UI_PORT") or "7860"),
        local_mode=local,
        on_cloud_run=on_cloud_run,
        assertion_key=_secret(env, "VISITOR_ASSERTION_KEY"),
        cookie_secret=_secret(env, "UI_SECRET"),
        turnstile_site_key=(env.get("TURNSTILE_SITE_KEY") or "").strip() or None,
        turnstile_secret=_secret(env, "TURNSTILE_SECRET"),
        trusted_proxy_hops=int(
            env.get("UI_TRUSTED_PROXY_HOPS") or ("0" if local else "1")
        ),
    )
