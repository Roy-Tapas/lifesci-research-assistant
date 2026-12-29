"""Where did the time go? Read a compare-*.json file's runs from a local Jaeger (or Google Cloud
Trace) and print a table.

    uv run python scripts/trace_report.py docs/results/compare-<label>-<time>.json [--log agent.log]
    uv run python scripts/trace_report.py runs.json --source gcp [--project ID]

``--source gcp`` reads Cloud Trace with your own gcloud login (``gcloud auth print-access-token``;
the token is never printed), finds each run by its run_id, and names each subagent "research" if
it used search_literature and "review" otherwise (the live traces carry no tool details). The
file needs the same shape as a compare file: ``{"generated": "...", "records": [{"question_id",
"run_id", "latency_s", "mode": "agentic"}]}``.

Free: no model call. Needs the trace stack (compose.trace.yaml) still running, because Jaeger keeps
traces in memory. ``--log`` is `docker compose logs -t --no-log-prefix agent` saved to a file, used
only to name the reason codes of rejected final answers (the trace does not carry them).
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from evals.trace_report import (
    CLOUD_TRACE_URL,
    COLUMNS,
    JAEGER_URL,
    TraceStats,
    analyze,
    cloud_trace_link,
    denial_codes,
    has_root,
    name_subagents,
    parse_generated,
    pick_trace,
    render_markdown,
    row,
    spans_from_cloud_trace,
    spans_from_v3,
    trace_link,
    traces_for_run,
    v3_query,
)


def gcloud_token() -> str:
    """The signed-in user's access token. Held in memory only, never printed or saved."""
    out = subprocess.run(
        ["gcloud", "auth", "print-access-token"],
        capture_output=True, text=True, check=True, shell=sys.platform == "win32",
    )  # fmt: skip
    return out.stdout.strip()


def gcp_project() -> str:
    out = subprocess.run(
        ["gcloud", "config", "get-value", "project"],
        capture_output=True, text=True, check=True, shell=sys.platform == "win32",
    )  # fmt: skip
    return out.stdout.strip()


def fetch_cloud_trace(
    project: str, token: str, start: datetime, end: datetime
) -> dict[str, object]:
    """Every trace (all spans) that started in [start, end], following the pages."""
    headers = {"Authorization": f"Bearer {token}", "x-goog-user-project": project}
    params = {
        "view": "COMPLETE",
        "pageSize": "1000",
        "startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endTime": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    traces: list[object] = []
    while True:
        resp = httpx.get(
            f"{CLOUD_TRACE_URL}/projects/{project}/traces",
            params=params, headers=headers, timeout=60,
        )  # fmt: skip
        resp.raise_for_status()
        body = resp.json()
        traces.extend(body.get("traces", []))
        if not body.get("nextPageToken"):
            return {"traces": traces}
        params["pageToken"] = body["nextPageToken"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("compare_json", type=Path)
    ap.add_argument("--source", choices=("jaeger", "gcp"), default="jaeger")
    ap.add_argument(
        "--project", help="Google Cloud project (gcp source; default: gcloud's)"
    )
    ap.add_argument("--jaeger", default=JAEGER_URL)
    ap.add_argument("--log", type=Path, help="saved agent container log (reason codes)")
    ap.add_argument("--out", type=Path, help="also write the markdown table here")
    args = ap.parse_args()
    data = json.loads(args.compare_json.read_text(encoding="utf-8"))
    log_text = args.log.read_text(encoding="utf-8") if args.log else ""
    generated = parse_generated(str(data["generated"]))
    rows: list[list[str]] = []
    links: dict[str, str] = {}
    codes_all: Counter[str] = Counter()
    all_stats: dict[str, TraceStats] = {}
    gcp_spans = None
    project = args.project or (gcp_project() if args.source == "gcp" else "")
    roots: dict[str, bool] = {}
    if args.source == "gcp":
        window_start = generated - timedelta(hours=24)
        payload = fetch_cloud_trace(
            project, gcloud_token(), window_start, datetime.now(UTC)
        )
        gcp_spans = spans_from_cloud_trace(payload)
    for rec in data["records"]:
        if rec.get("mode") != "agentic" or not rec.get("run_id"):
            continue
        q = rec["question_id"]
        if gcp_spans is not None:
            spans = name_subagents(pick_trace(traces_for_run(gcp_spans, rec["run_id"])))
            roots[q] = has_root(spans)
        else:
            # The trace is in Jaeger's memory, so the run happened between the file's time and 24 h before.
            params = v3_query(rec["run_id"], generated - timedelta(hours=24), generated)
            resp = httpx.get(f"{args.jaeger}/api/v3/traces", params=params, timeout=30)
            resp.raise_for_status()
            spans = pick_trace(spans_from_v3(resp.json()))
        stats = analyze(spans) if spans else None
        rows.append(row(q, float(rec.get("latency_s") or 0), stats))
        if stats:
            links[q] = (
                cloud_trace_link(stats.trace_id, project)
                if gcp_spans is not None
                else trace_link(stats.trace_id, args.jaeger)
            )
            all_stats[q] = stats
            if log_text and spans:
                lo = min(s.start for s in spans)
                hi = max(s.end for s in spans)
                codes_all.update(denial_codes(log_text, lo, hi))
    table = render_markdown(rows, links)
    print(table)
    print("\ncolumns:", ", ".join(COLUMNS))
    if codes_all:
        print("\nrejection reason codes (from the agent log):", dict(codes_all))
    if roots:
        lost = [q for q, ok in roots.items() if not ok]
        print(
            "\nroot span present for:",
            f"{sum(roots.values())} of {len(roots)} traces",
            f"(spans are being lost for: {', '.join(lost)})" if lost else "",
        )
    missing = [r[0] for r in rows if r[2] == "no trace"]
    if missing:
        print("\nno trace found for:", ", ".join(missing), file=sys.stderr)
    if args.out:
        args.out.write_text(table + "\n", encoding="utf-8")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
