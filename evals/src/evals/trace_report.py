"""Read Claude Code traces from a local Jaeger and say where one run's time went. Free: no model call.

Span names (Claude Code, OpenTelemetry): claude_code.interaction (the root), .llm_request, .tool,
.tool.execution, .tool.blocked_on_user. A subagent's spans sit under the Agent tool's
``tool.execution`` span. A final answer rejected by our code is a StructuredOutput tool whose
``tool.blocked_on_user`` span has decision=reject. Times are wall clock: overlapping spans of one
kind are merged, so nothing is counted twice.
"""

import json
import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

JAEGER_URL = "http://localhost:16686"
CLOUD_TRACE_URL = "https://cloudtrace.googleapis.com/v1"
Interval = tuple[float, float]
# Slack when asking whether a subagent's own work ended after the Agent tool span that holds it.
BACKGROUND_TOLERANCE_S = 0.05


class Span(BaseModel):
    span_id: str
    parent_id: str
    trace_id: str
    name: str
    start: float  # seconds
    end: float
    attrs: dict[str, str] = Field(default_factory=dict)

    @property
    def interval(self) -> Interval:
        return (self.start, self.end)


class TraceStats(BaseModel):
    trace_id: str
    trace_s: float  # the root interaction span
    research_s: float
    review_s: float
    supervisor_s: float
    tools_s: float
    unattributed_s: float  # inside the trace, covered by no model call or tool
    model_calls: int
    output_tokens: int
    rejected_answers: int
    rewrite_s: float  # after each rejection: until the next supervisor model call ends
    review_rounds: int
    efforts: list[str]
    background_agents: list[
        str
    ]  # subagents that were still working after their Agent span ended
    models: dict[str, int]


def _num(value: dict[str, Any]) -> str:
    return str(next(iter(value.values()))) if value else ""


def spans_from_v3(payload: dict[str, Any]) -> list[Span]:
    """Flatten a Jaeger /api/v3/traces reply (OTLP JSON) into spans."""
    out: list[Span] = []
    result = payload.get("result", payload)
    for resource in result.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            for s in scope.get("spans", []):
                attrs = {
                    a["key"]: _num(a.get("value", {})) for a in s.get("attributes", [])
                }
                out.append(
                    Span(
                        span_id=s["spanId"],
                        parent_id=s.get("parentSpanId", ""),
                        trace_id=s["traceId"],
                        name=s["name"],
                        start=int(s["startTimeUnixNano"]) / 1e9,
                        end=int(s["endTimeUnixNano"]) / 1e9,
                        attrs=attrs,
                    )
                )
    return out


def merge(intervals: list[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for a, b in sorted(i for i in intervals if i[1] > i[0]):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def wall(intervals: list[Interval]) -> float:
    """Wall-clock seconds covered by the intervals, overlaps counted once."""
    return sum(b - a for a, b in merge(intervals))


def _agent_role(span: Span, by_id: dict[str, Span]) -> str:
    """research, review or supervisor: the nearest Agent tool span above this span says which."""
    cur = by_id.get(span.parent_id)
    while cur is not None:
        if cur.name == "claude_code.tool" and cur.attrs.get("tool_name") == "Agent":
            return cur.attrs.get("subagent_type") or "subagent"
        cur = by_id.get(cur.parent_id)
    return "supervisor"


def _descendants(root: Span, children: dict[str, list[Span]]) -> list[Span]:
    found: list[Span] = []
    stack = list(children.get(root.span_id, []))
    while stack:
        s = stack.pop()
        found.append(s)
        stack.extend(children.get(s.span_id, []))
    return found


def analyze(spans: list[Span]) -> TraceStats:
    """Wall-clock breakdown of one trace (all spans must share a trace id)."""
    by_id = {s.span_id: s for s in spans}
    children: dict[str, list[Span]] = {}
    for s in spans:
        children.setdefault(s.parent_id, []).append(s)
    roots = [s for s in spans if s.name == "claude_code.interaction"]
    root = max(roots, key=lambda s: s.end - s.start) if roots else None
    llm = [s for s in spans if s.name == "claude_code.llm_request"]
    tools = [
        s
        for s in spans
        if s.name == "claude_code.tool" and s.attrs.get("tool_name") != "Agent"
    ]
    by_role: dict[str, list[Interval]] = {
        "research": [],
        "review": [],
        "supervisor": [],
    }
    for s in llm:
        by_role.setdefault(_agent_role(s, by_id), []).append(s.interval)
    agent_spans = [
        s
        for s in spans
        if s.name == "claude_code.tool" and s.attrs.get("tool_name") == "Agent"
    ]
    background = []
    for a in agent_spans:
        inner = [d for d in _descendants(a, children) if d.name != a.name]
        if inner and max(d.end for d in inner) > a.end + BACKGROUND_TOLERANCE_S:
            background.append(a.attrs.get("subagent_type") or "subagent")
    covered = [s.interval for s in llm] + [s.interval for s in tools]
    trace_s = (root.end - root.start) if root else wall([s.interval for s in spans])
    rejects = sorted(
        (
            s
            for s in spans
            if s.name == "claude_code.tool.blocked_on_user"
            and s.attrs.get("decision") == "reject"
            and s.attrs.get("tool_name") == "StructuredOutput"
        ),
        key=lambda s: s.end,
    )
    sup_calls = sorted(
        (s for s in llm if _agent_role(s, by_id) == "supervisor"), key=lambda s: s.start
    )
    rewrite = 0.0
    for r in rejects:
        nxt = next((c for c in sup_calls if c.start >= r.start), None)
        if nxt is not None:
            rewrite += max(0.0, nxt.end - r.end)
    return TraceStats(
        trace_id=spans[0].trace_id if spans else "",
        trace_s=trace_s,
        research_s=wall(by_role.get("research", [])),
        review_s=wall(by_role.get("review", [])),
        supervisor_s=wall(by_role.get("supervisor", [])),
        tools_s=wall([s.interval for s in tools]),
        unattributed_s=max(0.0, trace_s - wall(covered)),
        model_calls=len(llm),
        output_tokens=sum(int(s.attrs.get("output_tokens") or 0) for s in llm),
        rejected_answers=len(rejects),
        rewrite_s=rewrite,
        review_rounds=sum(
            1 for a in agent_spans if a.attrs.get("subagent_type") == "review"
        ),
        efforts=sorted({s.attrs["effort"] for s in llm if s.attrs.get("effort")}),
        background_agents=background,
        models=dict(Counter(s.attrs.get("model", "?") for s in llm)),
    )


def trace_link(trace_id: str, base: str = JAEGER_URL) -> str:
    return f"{base}/trace/{trace_id}"


def v3_query(
    run_id: str, started: datetime, finished: datetime, service: str = "lifesci-agent"
) -> dict[str, str]:
    """Query parameters for GET /api/v3/traces, selecting one run by its run_id attribute."""
    pad = timedelta(minutes=10)

    def iso(t: datetime) -> str:
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "query.service_name": service,
        "query.start_time_min": iso(started - pad),
        "query.start_time_max": iso(finished + pad),
        "query.num_traces": "20",
        "query.attributes": json.dumps({"run_id": run_id}, separators=(",", ":")),
    }


def parse_generated(text: str) -> datetime:
    """The compare file's ``generated`` field: "2026-12-28 15:56 UTC" (or ISO) as an aware UTC time."""
    from datetime import UTC

    clean = text.strip().removesuffix("UTC").strip()
    try:
        t = datetime.strptime(clean, "%Y-%m-%d %H:%M")
    except ValueError:
        t = datetime.fromisoformat(clean)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


LOG_LINE = re.compile(r"^(\S+?)Z? WARNING:\S+ hook denied: code=(\S+)")


def denial_codes(log_text: str, start: float, end: float) -> Counter[str]:
    """Hook-denial codes from the agent log whose timestamp falls inside [start, end] (epoch s)."""
    codes: Counter[str] = Counter()
    for line in log_text.splitlines():
        m = LOG_LINE.match(line)
        if not m:
            continue
        stamp = m.group(1)[:26]
        try:
            from datetime import UTC

            t = datetime.fromisoformat(stamp).replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
        if start - 1 <= t <= end + 1:
            codes[m.group(2)] += 1
    return codes


def pick_trace(spans: list[Span]) -> list[Span]:
    """When a query returns several traces for one run id, the one with the longest root."""
    by_trace: dict[str, list[Span]] = {}
    for s in spans:
        by_trace.setdefault(s.trace_id, []).append(s)
    if not by_trace:
        return []
    return max(by_trace.values(), key=lambda v: wall([s.interval for s in v]))


COLUMNS = (
    "question", "client_s", "trace_s", "research", "review", "supervisor", "tools",
    "idle", "calls", "out_tok", "rejects", "rewrite", "reviews", "effort", "bg",
)  # fmt: skip


def row(
    question: str, client_s: float, stats: TraceStats | None, base: str = JAEGER_URL
) -> list[str]:
    if stats is None:
        return [question, f"{client_s:.1f}"] + ["no trace"] + [""] * (len(COLUMNS) - 3)
    return [
        question,
        f"{client_s:.1f}",
        f"{stats.trace_s:.1f}",
        f"{stats.research_s:.1f}",
        f"{stats.review_s:.1f}",
        f"{stats.supervisor_s:.1f}",
        f"{stats.tools_s:.1f}",
        f"{stats.unattributed_s:.1f}",
        str(stats.model_calls),
        str(stats.output_tokens),
        str(stats.rejected_answers),
        f"{stats.rewrite_s:.1f}",
        str(stats.review_rounds),
        "/".join(stats.efforts) or "?",
        ",".join(stats.background_agents) or "-",
    ]


def render_markdown(rows: list[list[str]], links: dict[str, str]) -> str:
    lines = [
        "| " + " | ".join(COLUMNS) + " | trace |",
        "|" + "---|" * (len(COLUMNS) + 1),
    ]
    for r in rows:
        lines.append("| " + " | ".join(r) + f" | {links.get(r[0], '')} |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# Google Cloud Trace (the live agent, through the collector sidecar). The collector keeps only an
# allow-list of attributes, so tool details are absent and a subagent has no ``subagent_type``.


def _rfc3339(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def spans_from_cloud_trace(payload: dict[str, Any]) -> list[Span]:
    """Flatten a Cloud Trace v1 ``traces.list`` reply (view=COMPLETE) into spans.

    v1 keeps a span's attributes as string labels, and its ids as decimal strings."""
    out: list[Span] = []
    for trace in payload.get("traces", []):
        for s in trace.get("spans", []):
            out.append(
                Span(
                    span_id=str(s["spanId"]),
                    parent_id=str(s.get("parentSpanId", "")),
                    trace_id=trace["traceId"],
                    name=s["name"],
                    start=_rfc3339(s["startTime"]),
                    end=_rfc3339(s["endTime"]),
                    attrs={k: str(v) for k, v in (s.get("labels") or {}).items()},
                )
            )
    return out


def _attr(span: Span, key: str) -> str:
    """An attribute by name, whether stored as ``key`` or under a prefix such as ``g.co/r/.../key``."""
    if key in span.attrs:
        return span.attrs[key]
    for name, value in span.attrs.items():
        if name.endswith(("/" + key, "." + key)):
            return value
    return ""


def traces_for_run(spans: list[Span], run_id: str) -> list[Span]:
    """The spans of the trace (or traces) in which some span carries this run_id."""
    ids = {s.trace_id for s in spans if _attr(s, "run_id") == run_id}
    return [s for s in spans if s.trace_id in ids]


def name_subagents(spans: list[Span]) -> list[Span]:
    """Give each Agent tool span a ``subagent_type`` when the trace has none (no tool details).

    A subagent that used search_literature is "research"; any other is "review". Spans that
    already say what they are keep it."""
    children: dict[str, list[Span]] = {}
    for s in spans:
        children.setdefault(s.parent_id, []).append(s)
    for a in spans:
        if a.name != "claude_code.tool" or a.attrs.get("tool_name") != "Agent":
            continue
        if a.attrs.get("subagent_type"):
            continue
        used = {
            d.attrs.get("tool_name", "")
            for d in _descendants(a, children)
            if d.name == "claude_code.tool"
        }
        searched = any(t.endswith("search_literature") for t in used)
        a.attrs["subagent_type"] = "research" if searched else "review"
    return spans


def has_root(spans: list[Span]) -> bool:
    """True when the trace holds its root span (claude_code.interaction): none was lost."""
    return any(s.name == "claude_code.interaction" for s in spans)


def cloud_trace_link(trace_id: str, project: str) -> str:
    return (
        "https://console.cloud.google.com/traces/explorer;traceId="
        f"{trace_id}?project={project}"
    )
