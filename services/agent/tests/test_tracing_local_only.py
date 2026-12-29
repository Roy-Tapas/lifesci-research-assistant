"""Tracing is local-only: the overlay adds it, the cloud files do not, and Cloud Run refuses tool details."""

from pathlib import Path

import pytest
from core import logs
from lifesci_agent import agent_settings as s
from lifesci_agent import runner
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[3]
RUN_ID = "3aa36a13-ea94-480c-964f-0ff85f8fce73"
NAMES = (
    "CLAUDE_CODE_ENABLE_TELEMETRY",
    "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA",
    "OTEL_TRACES_EXPORTER",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_LOG_TOOL_DETAILS",
    "OTEL_RESOURCE_ATTRIBUTES",
)


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in (*s.CONTENT_LOGGING_VARIABLES, *s.CLOUD_RUN_MARKERS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("MCP_TOKEN", "t")
    monkeypatch.setattr(s, "load_dotenv", lambda: None)
    return monkeypatch


def lines() -> list[str]:
    body = (ROOT / "compose.trace.yaml").read_text(encoding="utf-8")
    return [
        x.strip()
        for x in body.splitlines()
        if x.strip() and not x.lstrip().startswith("#")
    ]


def test_the_overlay_adds_jaeger_on_localhost_and_the_agent_variables() -> None:
    got = lines()
    assert "image: jaegertracing/jaeger:2.23.0" in got
    assert '- "127.0.0.1:16686:16686"' in got
    for want in (
        'CLAUDE_CODE_ENABLE_TELEMETRY: "1"',
        "OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318",
        "OTEL_SERVICE_NAME: lifesci-agent",
        'OTEL_LOG_TOOL_DETAILS: "1"',
    ):
        assert want in got
    # only two services, and no published port other than the local viewer
    assert got.count("ports:") == 1
    assert [
        x for x in got if x.endswith(":") and x.startswith(("jaeger", "agent"))
    ] == [
        "jaeger:",
        "agent:",
    ]
    assert "LOCAL TRACING ONLY" in (ROOT / "compose.trace.yaml").read_text("utf-8")


def test_neither_the_default_compose_file_nor_deploy_files_set_them() -> None:
    files = [
        ROOT / "compose.yaml",
        *(ROOT / "scripts" / "deploy").glob("*.ps1"),
        ROOT / "deploy" / "docker" / "agent.Dockerfile",
    ]
    for path in files:
        body = path.read_text(encoding="utf-8")
        for name in (*NAMES, "OTEL_SERVICE_NAME", "jaeger"):
            assert name not in body, (path, name)


def settings() -> s.AgentSettings:
    return s.AgentSettings(
        anthropic_api_key=SecretStr("sk"), model="m", mcp_token=SecretStr("t")
    )


def test_the_run_id_is_passed_to_the_trace_resource_when_bound() -> None:
    token = logs.bind_run_id(RUN_ID)
    try:
        o = runner.build_options(settings(), [])
    finally:
        logs._run_id.reset(token)
    assert o.env["OTEL_RESOURCE_ATTRIBUTES"] == f"run_id={RUN_ID}"
    assert o.env["ANTHROPIC_API_KEY"] == "sk"


def test_no_run_id_means_no_resource_attribute() -> None:
    assert set(runner.build_options(settings(), []).env) == {
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",
    }


@pytest.mark.parametrize("marker", s.CLOUD_RUN_MARKERS)
def test_tool_details_are_refused_on_cloud_run(
    env: pytest.MonkeyPatch, marker: str
) -> None:
    env.setenv("OTEL_LOG_TOOL_DETAILS", "1")
    env.setenv(marker, "lifesci-agent")
    with pytest.raises(RuntimeError, match="refused on Cloud Run"):
        s.load_agent_settings()


@pytest.mark.parametrize("marker", s.CLOUD_RUN_MARKERS)
def test_cloud_run_without_tool_details_and_a_laptop_with_them_both_load(
    env: pytest.MonkeyPatch, marker: str
) -> None:
    env.setenv(marker, "lifesci-agent")
    s.load_agent_settings()
    env.delenv(marker)
    env.setenv("OTEL_LOG_TOOL_DETAILS", "1")
    s.load_agent_settings()


@pytest.mark.parametrize("variable", s.CONTENT_LOGGING_VARIABLES)
@pytest.mark.parametrize("marker", s.CLOUD_RUN_MARKERS)
def test_each_content_switch_is_refused_on_cloud_run(
    env: pytest.MonkeyPatch, marker: str, variable: str
) -> None:
    env.setenv(variable, "1")
    env.setenv(marker, "lifesci-agent")
    with pytest.raises(RuntimeError, match=f"{variable}.*refused on Cloud Run"):
        s.load_agent_settings()


def test_the_three_content_switches_are_the_ones_the_collector_sidecar_never_gets() -> (
    None
):
    assert s.CONTENT_LOGGING_VARIABLES == (
        "OTEL_LOG_TOOL_DETAILS",
        "OTEL_LOG_USER_PROMPTS",
        "OTEL_LOG_TOOL_CONTENT",
    )


def test_on_a_laptop_the_content_switches_still_load(env: pytest.MonkeyPatch) -> None:
    for variable in s.CONTENT_LOGGING_VARIABLES:
        env.setenv(variable, "1")
    s.load_agent_settings()
