"""Cloud Trace for the agent (ADR 0029): what the Terraform files and the collector config say.

Text and YAML checks, no Google call. `terraform validate` is run separately."""

import re
from pathlib import Path

import yaml

TF = Path(__file__).resolve().parents[2] / "infra" / "terraform"
CONTENT_VARIABLES = (
    "OTEL_LOG_TOOL_DETAILS",
    "OTEL_LOG_USER_PROMPTS",
    "OTEL_LOG_TOOL_CONTENT",
)
ALLOWED = [
    "run_id", "service.name", "span.type", "model", "effort", "agent_id", "parent_agent_id",
    "tool_name", "tool_use_id", "duration_ms", "ttft_ms", "input_tokens", "output_tokens",
    "cache_read_tokens", "cache_creation_tokens", "stop_reason", "attempt", "success",
    "status_code", "error_class", "decision", "source", "query_source_safe",
]  # fmt: skip


def code(name: str) -> str:
    """A Terraform file without its comment lines."""
    text = (TF / name).read_text(encoding="utf-8")
    return "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))


def collector() -> dict:
    return yaml.safe_load((TF / "otel" / "collector.yaml").read_text(encoding="utf-8"))


def test_tracing_is_off_by_default_and_one_switch_controls_everything() -> None:
    variables = code("variables.tf")
    assert re.search(
        r'variable "agent_tracing" \{[^}]*default\s*=\s*false', variables, re.DOTALL
    )
    uses = {p.name for p in TF.glob("*.tf") if "var.agent_tracing" in code(p.name)}
    assert uses == {"services.tf", "iam.tf"}


def test_only_the_agent_gets_the_sidecar_and_it_is_pinned_by_digest() -> None:
    services = code("services.tf")
    assert re.search(
        r'dynamic "containers" \{\s*for_each = each\.key == "agent" && var\.agent_tracing',
        services,
    )
    assert (
        services.count('dynamic "containers"') == 1
        and services.count("otel-collector") == 2
    )
    image = re.search(r'otel_collector_image\s*=\s*"([^"]+)"', services)
    assert image is not None
    assert re.fullmatch(
        r"us-docker\.pkg\.dev/cloud-ops-agents-artifacts/google-cloud-opentelemetry-collector/"
        r"otelcol-google@sha256:[0-9a-f]{64}",
        image[1],
    )
    assert 'args  = ["--config=env:COLLECTOR_CONFIG"]' in services
    assert "port = 13133" in services


def test_the_sidecar_fits_the_documented_limits() -> None:
    services = code("services.tf")
    cpu = float(
        re.search(r'limits\s*=\s*\{ cpu = "([0-9.]+)", memory = "256Mi" \}', services)[
            1
        ]
    )  # type: ignore[index]
    assert (
        0.08 <= cpu <= 1
    )  # smallest allowed is 0.08; below 1 needs concurrency 1 (the agent's)
    assert re.search(
        r"agent = \{\s*cpu\s*=\s*\"1\"\s*memory\s*=\s*\"2Gi\"\s*concurrency = 1",
        services,
    )


def test_the_traced_agent_container_is_named_has_a_port_and_waits_for_the_collector() -> (
    None
):
    services = code("services.tf")
    assert (
        'name       = each.key == "agent" && var.agent_tracing ? "agent" : null'
        in services
    )
    assert '["otel-collector"]' in services and "container_port = 8080" in services
    # CPU always allocated (cpu_idle false) only for the traced agent, in every container
    assert re.search(r'name == "agent" && var\.agent_tracing', services)
    assert services.count("cpu_idle          = false") == 1  # the sidecar's own line


def test_the_content_variables_are_nowhere_in_the_cloud_configuration() -> None:
    for path in [*TF.glob("*.tf"), TF / "otel" / "collector.yaml"]:
        body = (
            code(path.name)
            if path.suffix == ".tf"
            else path.read_text(encoding="utf-8")
        )
        for name in CONTENT_VARIABLES:
            assert name not in body, (path.name, name)
    env = re.search(
        r"agent_tracing_env = var\.agent_tracing \? \{(.*?)\} : \{\}",
        code("services.tf"),
        re.DOTALL,
    )
    assert env is not None
    assert 'OTEL_EXPORTER_OTLP_ENDPOINT         = "http://127.0.0.1:4318"' in env[1]


def test_the_agent_account_gets_only_the_traces_writer_role_and_stays_private() -> None:
    iam = code("iam.tf")
    roles = re.findall(r'role\s*=\s*"(roles/telemetry[^"]*)"', iam)
    assert roles == ["roles/telemetry.tracesWriter"]
    block = re.search(
        r'resource "google_project_iam_member" "agent_traces_writer" \{(.*?)\n\}',
        iam,
        re.DOTALL,
    )
    assert block and block[1].count("app[") == 1 and 'app["agent"]' in block[1]
    # nothing but the ui can ever be public
    assert iam.count("allUsers") == 1
    public = re.search(
        r'resource "google_cloud_run_v2_service_iam_member" "ui_public" \{(.*?)\n\}',
        iam,
        re.DOTALL,
    )
    assert public and 'app["ui"]' in public[1] and "allUsers" in public[1]
    assert "INGRESS_TRAFFIC_ALL" in code(
        "services.tf"
    )  # reachability is decided by IAM, as before


def test_the_two_apis_are_enabled() -> None:
    apis = code("apis.tf")
    assert (
        '"telemetry.googleapis.com"' in apis and '"cloudtrace.googleapis.com"' in apis
    )


def test_the_collector_config_keeps_to_the_agreed_shape() -> None:
    cfg = collector()
    assert cfg["receivers"] == {
        "otlp": {"protocols": {"http": {"endpoint": "127.0.0.1:4318"}}}
    }
    assert cfg["extensions"]["health_check"]["endpoint"] == "0.0.0.0:13133"
    assert "google_client_auth" in cfg["extensions"]
    pipelines = cfg["service"]["pipelines"]
    assert list(pipelines) == ["traces"]
    assert pipelines["traces"]["processors"] == [
        "memory_limiter",
        "redaction",
        "resource",
        "batch",
    ]
    assert pipelines["traces"]["exporters"] == ["otlp_http"]
    redaction = cfg["processors"]["redaction"]
    assert redaction["allow_all_keys"] is False and redaction["allowed_keys"] == ALLOWED
    assert cfg["processors"]["batch"]["timeout"] == "200ms"
    exporter = cfg["exporters"]["otlp_http"]
    assert (
        exporter["endpoint"] == "https://telemetry.googleapis.com"
        and exporter["encoding"] == "proto"
    )
    assert exporter["auth"] == {"authenticator": "google_client_auth"}
    resource = cfg["processors"]["resource"]["attributes"]
    assert [a["key"] for a in resource] == [
        "gcp.project_id"
    ]  # after redaction, which would drop it


def test_the_dashboard_and_metrics_are_always_on_and_count_only_the_api() -> None:
    monitoring = code("monitoring.tf")
    assert "agent_tracing" not in monitoring
    assert (
        "count"
        not in re.search(
            r'resource "google_monitoring_dashboard" "agent" \{(.*?)dashboard_json',
            monitoring,
            re.DOTALL,
        )[1]
    )  # type: ignore[index]
    assert 'jsonPayload.service = \\"api\\"' in monitoring
    for label in re.findall(r'labels \{\s*key\s*=\s*"(\w+)"', monitoring):
        assert label in {"status", "mode", "code"}, (
            label
        )  # no run id, visitor, link or free text
    for name in (
        "number_not_in_quote",
        "quote_not_verbatim",
        "quote_too_short",
        "tag_citation_mismatch",
        "review_required",
    ):
        assert name in monitoring
    assert (
        monitoring.count('resource "google_monitoring_alert_policy"') == 5
    )  # the four alerts (1 + 3 in for_each) and the three added: failed, slow, down (5 resources)
