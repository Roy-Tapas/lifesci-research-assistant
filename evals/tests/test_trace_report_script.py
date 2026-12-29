"""scripts/trace_report.py --source gcp: the token stays private and Cloud Trace is read page by page."""

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "trace_report.py"


@pytest.fixture
def script() -> Any:
    spec = importlib.util.spec_from_file_location("trace_report_script", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_token_and_project_come_from_gcloud(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake(cmd: list[str], **kw: Any) -> Any:
        calls.append(cmd)
        return SimpleNamespace(
            stdout="tok-123\n" if "print-access-token" in cmd else "proj\n"
        )

    monkeypatch.setattr(script.subprocess, "run", fake)
    assert script.gcloud_token() == "tok-123"
    assert script.gcp_project() == "proj"
    assert calls[0][:3] == ["gcloud", "auth", "print-access-token"]


def test_fetch_follows_pages_and_sends_the_login_and_project(
    script: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    pages = [
        {"traces": [{"traceId": "a", "spans": []}], "nextPageToken": "p2"},
        {"traces": [{"traceId": "b", "spans": []}]},
    ]

    def fake_get(
        url: str, params: dict[str, str], headers: dict[str, str], timeout: int
    ) -> Any:
        seen.append({"url": url, "params": dict(params), "headers": headers})
        body = pages[len(seen) - 1]
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(script.httpx, "get", fake_get)
    start = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)
    got = script.fetch_cloud_trace(
        "proj", "tok", start, datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    )
    assert [t["traceId"] for t in got["traces"]] == ["a", "b"]
    assert seen[0]["url"].endswith("/v1/projects/proj/traces")
    assert seen[0]["params"]["view"] == "COMPLETE"
    assert seen[0]["params"]["startTime"] == "2026-12-29T09:00:00Z"
    assert seen[1]["params"]["pageToken"] == "p2"
    assert seen[0]["headers"] == {
        "Authorization": "Bearer tok",
        "x-goog-user-project": "proj",
    }


def test_main_with_the_gcp_source_prints_the_table_and_root_check(
    script: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def sp(
        sid: str, parent: str, name: str, t0: int, t1: int, **labels: str
    ) -> dict[str, Any]:
        return {
            "spanId": sid, "parentSpanId": parent, "name": name, "labels": labels,
            "startTime": f"2026-12-29T10:00:{t0:02d}Z", "endTime": f"2026-12-29T10:00:{t1:02d}Z",
        }  # fmt: skip

    payload = {
        "traces": [
            {"traceId": "T1", "spans": [
                sp("1", "", "claude_code.interaction", 0, 20, run_id="R1"),
                sp("2", "1", "claude_code.llm_request", 1, 9, model="m"),
            ]},
            {"traceId": "T2", "spans": [sp("5", "", "claude_code.llm_request", 0, 4, run_id="R2")]},
        ]
    }  # fmt: skip
    monkeypatch.setattr(script, "gcp_project", lambda: "proj")
    monkeypatch.setattr(script, "gcloud_token", lambda: "tok-SECRET-9")
    monkeypatch.setattr(script, "fetch_cloud_trace", lambda *a: payload)
    runs = tmp_path / "runs.json"
    runs.write_text(
        json.dumps({
            "generated": "2026-12-29 10:30 UTC",
            "records": [
                {"question_id": "q1", "run_id": "R1", "mode": "agentic", "latency_s": 21},
                {"question_id": "q2", "run_id": "R2", "mode": "agentic", "latency_s": 5},
            ],
        })
    )  # fmt: skip
    monkeypatch.setattr("sys.argv", ["trace_report.py", str(runs), "--source", "gcp"])
    assert script.main() == 0
    out = capsys.readouterr().out
    assert "traceId=T1?project=proj" in out and "traceId=T2?project=proj" in out
    assert "1 of 2 traces" in out and "spans are being lost for: q2" in out
    assert "SECRET-9" not in out
