"""API settings, read from the environment (and .env). Secrets are never logged."""

import os
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from core.contracts import RunLimits
from core.visitor import DEV_ASSERTION_KEY, MIN_KEY_CHARS
from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr, model_validator

DEFAULT_AGENT_URL = "http://127.0.0.1:8002"


def default_limits() -> RunLimits:
    return RunLimits(
        max_cost_usd=Decimal("0.50"),
        max_tokens=500_000,
        max_turns=8,
        timeout_seconds=120,
    )


class Settings(BaseModel):
    database_url: SecretStr = Field(min_length=1)
    agent_url: str = DEFAULT_AGENT_URL
    # The local test identity of ADR 0005. Never allowed on Cloud Run.
    local_identity: bool = False
    on_cloud_run: bool = False
    # Local development only (needs local_identity): higher limits that replace the public
    # visitor limit, the public daily total and the public spend cap of app.controls. In
    # production every limit comes from app.controls (ADR 0019).
    local_visitor_limit: int | None = Field(default=None, ge=1)
    local_daily_limit: int | None = Field(default=None, ge=1)
    local_cap_usd: Decimal | None = Field(default=None, gt=0)
    # The key the UI signs its 60-second assertions with (ADR 0019, G1). From Secret Manager in
    # production. The public development key is accepted only with the local test identity.
    assertion_key: SecretStr | None = None
    # Lets a scheduler or an operator call the sweep and retention endpoints with
    # `Authorization: Bearer <token>`. Unset (the default, and always locally): the endpoints are
    # off and answer 404. Never logged.
    admin_token: SecretStr | None = Field(default=None, min_length=32)
    # Model Armor template (projects/P/locations/L/templates/T). Required on Cloud Run: the local
    # stand-in screener is refused there (gates G5 and G7). Unset locally, the stand-in is used.
    model_armor_template: str | None = None
    # Tests only: another base URL for the Model Armor REST API. On Cloud Run it also needs
    # LIFESCI_ALLOW_FAKES=1, which only the local cloud-mode check sets (a test keeps both out
    # of the Terraform files).
    model_armor_base_url: str | None = None
    allow_fakes: bool = False
    lease_seconds: int = Field(default=150, ge=1)
    max_attempts: int = Field(default=2, ge=1)
    deadline_seconds: float = Field(default=120.0, gt=0)
    tail_poll_seconds: float = Field(default=0.25, gt=0)
    tail_max_seconds: float = Field(default=180.0, gt=0)
    # How long after its last message a session is still offered to a reloaded page.
    latest_session_seconds: int = Field(default=3600, ge=60)
    limits: RunLimits = Field(default_factory=default_limits)
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    @model_validator(mode="after")
    def refuse_test_identity_on_cloud_run(self) -> "Settings":
        if self.local_identity and self.on_cloud_run:
            raise ValueError("the local test identity must not be enabled on Cloud Run")
        return self

    @model_validator(mode="after")
    def cloud_run_needs_real_screening(self) -> "Settings":
        if self.on_cloud_run and not self.model_armor_template:
            raise ValueError(
                "MODEL_ARMOR_TEMPLATE is required on Cloud Run: "
                "the local screening stand-in must not run there"
            )
        if self.model_armor_base_url and self.on_cloud_run and not self.allow_fakes:
            raise ValueError(
                "MODEL_ARMOR_BASE_URL is for tests and not allowed on Cloud Run"
            )
        return self

    @model_validator(mode="after")
    def assertion_key_is_usable(self) -> "Settings":
        key = self.assertion_key.get_secret_value() if self.assertion_key else ""
        if not self.local_identity and len(key) < MIN_KEY_CHARS:
            raise ValueError(
                f"VISITOR_ASSERTION_KEY of at least {MIN_KEY_CHARS} characters is required"
            )
        if key == DEV_ASSERTION_KEY and not self.local_identity:
            raise ValueError(
                "the development assertion key needs the local test identity"
            )
        return self

    @property
    def signing_key(self) -> str:
        """The key assertions are verified with. Local test identity falls back to the dev key."""
        if self.assertion_key:
            return self.assertion_key.get_secret_value()
        return DEV_ASSERTION_KEY

    @property
    def allow_baseline(self) -> bool:
        """The baseline mode is for local comparison. Public visitors and links use agentic."""
        return self.local_identity

    @property
    def require_human(self) -> bool:
        """Public visitors need a passed Turnstile check, except with the local test identity."""
        return not self.local_identity

    @model_validator(mode="after")
    def local_limits_only_with_local_identity(self) -> "Settings":
        overrides = (
            self.local_visitor_limit,
            self.local_daily_limit,
            self.local_cap_usd,
        )
        if any(v is not None for v in overrides) and not self.local_identity:
            raise ValueError("local limit overrides need the local test identity")
        return self

    def limit_overrides(self) -> dict[str, Any]:
        """The app.controls settings these local values replace. Empty unless set."""
        found = {
            "public_visitor_limit": self.local_visitor_limit,
            "public_daily_limit": self.local_daily_limit,
            "public_cap_usd": self.local_cap_usd,
        }
        return {name: value for name, value in found.items() if value is not None}

    @model_validator(mode="after")
    def lease_outlasts_deadline(self) -> "Settings":
        # Otherwise a second worker could claim a run that is still executing.
        if self.lease_seconds <= self.deadline_seconds:
            raise ValueError("lease_seconds must be longer than deadline_seconds")
        return self


def optional_int(env: Mapping[str, str], name: str) -> int | None:
    """An integer from the environment. A missing or blank value is None."""
    value = env.get(name, "").strip()
    return int(value) if value else None


def optional_decimal(env: Mapping[str, str], name: str) -> Decimal | None:
    value = env.get(name, "").strip()
    return Decimal(value) if value else None


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read DATABASE_URL, AGENT_URL, VISITOR_ASSERTION_KEY, API_ADMIN_TOKEN, API_LOCAL_IDENTITY, API_HOST, API_PORT, K_SERVICE, MODEL_ARMOR_TEMPLATE and,
    for local development only (they need API_LOCAL_IDENTITY=1), API_USER_DAILY_LIMIT,
    API_GLOBAL_DAILY_LIMIT and API_DAILY_CAP_USD, which replace the public visitor limit, the
    public daily total and the public spend cap stored in app.controls."""
    if env is None:
        load_dotenv()
        env = os.environ
    if not env.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL not set; see .env.example")
    return Settings(
        database_url=SecretStr(env["DATABASE_URL"]),
        agent_url=env.get("AGENT_URL") or DEFAULT_AGENT_URL,
        local_identity=env.get("API_LOCAL_IDENTITY") == "1",
        assertion_key=(
            SecretStr(env["VISITOR_ASSERTION_KEY"])
            if env.get("VISITOR_ASSERTION_KEY")
            else None
        ),
        on_cloud_run=bool(env.get("K_SERVICE")),
        model_armor_template=env.get("MODEL_ARMOR_TEMPLATE") or None,
        model_armor_base_url=env.get("MODEL_ARMOR_BASE_URL") or None,
        allow_fakes=env.get("LIFESCI_ALLOW_FAKES") == "1",
        admin_token=(
            SecretStr(env["API_ADMIN_TOKEN"]) if env.get("API_ADMIN_TOKEN") else None
        ),
        host=env.get("API_HOST", "127.0.0.1"),
        port=int(env.get("API_PORT", "8000")),
        local_visitor_limit=optional_int(env, "API_USER_DAILY_LIMIT"),
        local_daily_limit=optional_int(env, "API_GLOBAL_DAILY_LIMIT"),
        local_cap_usd=optional_decimal(env, "API_DAILY_CAP_USD"),
    )
