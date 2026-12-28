"""Agent runtime settings, read from the environment (and .env). Secrets are never logged."""

import os

from core.baseline import BaselineStyle
from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr

from lifesci_agent.baseline import model_name

DEFAULT_MCP_URL = "http://127.0.0.1:8001/mcp"


class AgentSettings(BaseModel):
    anthropic_api_key: SecretStr = Field(min_length=1)
    model: str = Field(min_length=1)
    mcp_url: str = DEFAULT_MCP_URL
    mcp_token: SecretStr = Field(min_length=1)
    max_turns: int = Field(default=8, ge=1)
    max_budget_usd: float = Field(default=0.50, gt=0)
    # Evaluation only (a developer's computer): which prompt the baseline mode uses. Never set in
    # the cloud: load_agent_settings refuses it there.
    baseline_style: BaselineStyle = BaselineStyle.STANDARD


# Cloud Run sets one of these in every service and job container.
CLOUD_RUN_MARKERS = ("K_SERVICE", "CLOUD_RUN_JOB")


def baseline_style_from_env() -> BaselineStyle:
    """AGENT_BASELINE_VARIANT: unset or "standard", or "quote_first" (evaluation only).

    "quote_first" is refused on Cloud Run and for any word that is not one of the two, so the
    evaluation variant can never be reached in the cloud deployment, by mistake or on purpose.
    """
    word = (os.environ.get("AGENT_BASELINE_VARIANT") or "standard").strip().lower()
    try:
        style = BaselineStyle(word)
    except ValueError:
        raise RuntimeError(
            "AGENT_BASELINE_VARIANT must be standard or quote_first"
        ) from None
    if style is not BaselineStyle.STANDARD and any(
        os.environ.get(m) for m in CLOUD_RUN_MARKERS
    ):
        raise RuntimeError(
            "AGENT_BASELINE_VARIANT=quote_first is evaluation-only and is refused on Cloud Run"
        )
    return style


def load_agent_settings() -> AgentSettings:
    """Read ANTHROPIC_API_KEY, MCP_TOKEN, CLAUDE_MODEL, MCP_URL, AGENT_MAX_TURNS, AGENT_MAX_BUDGET_USD
    and AGENT_BASELINE_VARIANT (local evaluation only)."""
    load_dotenv()
    missing = [k for k in ("ANTHROPIC_API_KEY", "MCP_TOKEN") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} not set; see .env.example")
    return AgentSettings(
        anthropic_api_key=SecretStr(os.environ["ANTHROPIC_API_KEY"]),
        model=model_name(),
        mcp_url=os.environ.get("MCP_URL") or DEFAULT_MCP_URL,
        mcp_token=SecretStr(os.environ["MCP_TOKEN"]),
        max_turns=int(os.environ.get("AGENT_MAX_TURNS") or 8),
        max_budget_usd=float(os.environ.get("AGENT_MAX_BUDGET_USD") or 0.50),
        baseline_style=baseline_style_from_env(),
    )
