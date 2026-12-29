"""scripts/check_collector_export.py and check_collector_failure.py helpers (no Docker, no model)."""

import importlib.util
import json
import socket
from pathlib import Path
from typing import Any

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
CONFIG = (
    Path(__file__).resolve().parents[2] / "infra/terraform/otel/collector.yaml"
).read_text(encoding="utf-8")


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


export = load("check_collector_export")
failure = load("check_collector_failure")

LOG = """\
2026-12-28T18:57:28.0Z\tinfo\totlpreceiver@v0.166.0/otlp.go:205\tStarting HTTP server
ResourceSpans #0
Resource attributes:
     -> service.name: Str(lifesci-agent)
     -> gcp.project_id: Str(p)
Span #0
    Name           : claude_code.llm_request
Attributes:
     -> run_id: Str(R)
     -> model: Str(m)
Links:
SpanLink #0
     -> Trace ID: abc
     -> Attributes::
          -> link.type: Str(parent_of)
"""


def test_the_debug_config_swaps_only_the_exporter_and_its_login() -> None:
    debug = yaml.safe_load(export.debug_config(CONFIG))
    real = yaml.safe_load(CONFIG)
    assert debug["exporters"] == {"debug": {"verbosity": "detailed"}}
    assert debug["service"]["pipelines"]["traces"]["exporters"] == ["debug"]
    assert "google_client_auth" not in debug["extensions"]
    assert "google_client_auth" not in debug["service"]["extensions"]
    for same in ("receivers", "processors"):
        assert debug[same] == real[same]
    assert (
        debug["service"]["pipelines"]["traces"]["processors"]
        == real["service"]["pipelines"]["traces"]["processors"]
    )


def test_the_allow_list_includes_the_project_key_added_after_redaction() -> None:
    keys = export.allowed_keys(CONFIG)
    assert "gcp.project_id" in keys and "run_id" in keys and "question" not in keys


def test_attributes_and_span_names_are_read_from_the_debug_output() -> None:
    assert [k for k, _ in export.attributes(LOG)] == [
        "service.name",
        "gcp.project_id",
        "run_id",
        "model",
        "link.type",
    ]
    assert export.span_names(LOG) == ["claude_code.llm_request"]


def test_a_clean_log_passes_and_the_collectors_own_source_names_are_not_emails() -> (
    None
):
    assert export.problems(LOG, CONFIG, ["What happened"]) == []


@pytest.mark.parametrize(
    ("extra", "expect"),
    [
        ("     -> prompt: Str(hello)\n", "not on the allow-list: prompt"),
        ("     -> model: Str(What happened to weight)\n", "must not be exported"),
        ("     -> user: Str(someone@example.com)\n", "e-mail address"),
        ("          -> link.type: Str(other)\n", "not on the allow-list: link.type"),
    ],
)
def test_a_leak_is_reported(extra: str, expect: str) -> None:
    found = export.problems(LOG + extra, CONFIG, ["What happened"])
    assert any(expect in p for p in found), found


def test_a_log_without_spans_proves_nothing() -> None:
    assert any("no spans" in p for p in export.problems("nothing here", CONFIG, []))


def test_main_writes_the_config_and_checks_a_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "c.yaml"
    monkeypatch.setattr("sys.argv", ["x", "config", str(out)])
    assert export.main() == 0 and "debug" in out.read_text()
    log, needles = tmp_path / "l.log", tmp_path / "n.json"
    log.write_text(LOG, encoding="utf-8")
    needles.write_text(json.dumps(["never-there"]), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["x", "check", str(log), "--needles", str(needles)])
    assert export.main() == 0 and "PASS" in capsys.readouterr().out
    needles.write_text(json.dumps(["lifesci-agent"]), encoding="utf-8")
    assert export.main() == 1


def test_failure_check_helpers() -> None:
    assert failure.sse("e", {"a": 1}) == b'event: e\ndata: {"a": 1}\n\n'
    port = failure.free_port()
    assert 1024 < port < 65536
    hole = failure.blackhole(port)
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass  # accepted, never answered
    hole.close()
    server = failure.serve(failure.Sink, failure.free_port())
    server.shutdown()
