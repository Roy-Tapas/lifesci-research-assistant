"""trace_report: wall-clock breakdown of a Claude Code trace, from a small saved example (outcome-08)."""

import json
from pathlib import Path

import pytest

from evals import trace_report as t

FIXTURE = Path(__file__).parent / "fixtures" / "trace_outcome08.json"


def example() -> list[t.Span]:
    return t.spans_from_v3(json.loads(FIXTURE.read_text(encoding="utf-8")))


def span(
    sid: str, parent: str, name: str, start: float, end: float, **attrs: str
) -> t.Span:
    return t.Span(
        span_id=sid,
        parent_id=parent,
        trace_id="T",
        name=name,
        start=start,
        end=end,
        attrs=attrs,
    )


def test_overlapping_intervals_count_once() -> None:
    assert t.merge([(0, 2), (1, 3), (5, 6)]) == [(0, 3), (5, 6)]
    assert t.wall([(0, 2), (1, 3), (5, 6)]) == 4.0
    assert t.wall([(1, 1)]) == 0.0


def test_the_example_trace_breaks_down_by_role() -> None:
    s = t.analyze(example())
    assert s.trace_id == "0123456789abcdef0123456789abcdef"
    assert round(s.trace_s, 1) == 36.4
    assert (s.research_s, s.review_s) == (
        pytest.approx(7.9, abs=0.1),
        pytest.approx(10.5, abs=0.1),
    )
    assert s.supervisor_s == pytest.approx(16.1, abs=0.1)
    assert s.tools_s == pytest.approx(1.6, abs=0.1)
    assert s.model_calls == 10 and s.output_tokens == 5267
    assert s.review_rounds == 1 and s.efforts == ["medium"]
    assert s.background_agents == []
    parts = s.research_s + s.review_s + s.supervisor_s + s.tools_s + s.unattributed_s
    assert parts == pytest.approx(s.trace_s, abs=0.5)


def test_one_rejected_final_answer_and_the_rewrite_after_it() -> None:
    s = t.analyze(example())
    assert s.rejected_answers == 1
    assert s.rewrite_s == pytest.approx(4.5, abs=0.1)


def test_subagent_calls_are_not_counted_as_supervisor_time() -> None:
    spans = [
        span("root", "", "claude_code.interaction", 0, 10),
        span(
            "a",
            "root",
            "claude_code.tool",
            1,
            6,
            tool_name="Agent",
            subagent_type="research",
        ),
        span("ax", "a", "claude_code.tool.execution", 1, 6, tool_name="Agent"),
        span("m1", "ax", "claude_code.llm_request", 1, 5, output_tokens="10"),
        span("m2", "root", "claude_code.llm_request", 6, 9, output_tokens="5"),
    ]
    s = t.analyze(spans)
    assert (s.research_s, s.supervisor_s, s.review_s) == (4.0, 3.0, 0.0)
    assert s.output_tokens == 15 and s.unattributed_s == 3.0


def test_parallel_model_calls_are_not_double_counted() -> None:
    spans = [
        span("root", "", "claude_code.interaction", 0, 10),
        span("m1", "root", "claude_code.llm_request", 0, 6),
        span("m2", "root", "claude_code.llm_request", 4, 8),
    ]
    s = t.analyze(spans)
    assert s.supervisor_s == 8.0 and s.model_calls == 2


def test_a_background_subagent_is_flagged() -> None:
    spans = [
        span("root", "", "claude_code.interaction", 0, 20),
        span(
            "a",
            "root",
            "claude_code.tool",
            1,
            2,
            tool_name="Agent",
            subagent_type="review",
        ),
        span("ax", "a", "claude_code.tool.execution", 1, 2, tool_name="Agent"),
        span("m1", "ax", "claude_code.llm_request", 1, 9),
    ]
    assert t.analyze(spans).background_agents == ["review"]


def test_a_foreground_subagent_is_not_flagged() -> None:
    spans = [
        span("root", "", "claude_code.interaction", 0, 20),
        span(
            "a",
            "root",
            "claude_code.tool",
            1,
            9,
            tool_name="Agent",
            subagent_type="review",
        ),
        span("ax", "a", "claude_code.tool.execution", 1, 9, tool_name="Agent"),
        span("m1", "ax", "claude_code.llm_request", 1, 9),
    ]
    assert t.analyze(spans).background_agents == []


def test_accepted_structured_output_is_not_a_rejection() -> None:
    spans = [
        span("root", "", "claude_code.interaction", 0, 5),
        span(
            "b",
            "x",
            "claude_code.tool.blocked_on_user",
            1,
            1,
            decision="accept",
            tool_name="StructuredOutput",
        ),
    ]
    assert t.analyze(spans).rejected_answers == 0


def test_link_and_query() -> None:
    assert t.trace_link("abc") == "http://localhost:16686/trace/abc"
    start = t.parse_generated("2026-12-28 15:56 UTC")
    q = t.v3_query("rid", start, start)
    assert q["query.service_name"] == "lifesci-agent"
    assert q["query.attributes"] == '{"run_id":"rid"}'
    assert q["query.start_time_min"] == "2026-12-28T15:46:00Z"


def test_denial_codes_inside_the_window_only() -> None:
    log = (
        "2026-12-28T10:00:05.000000000Z WARNING:lifesci_agent.hooks:agent hook denied: code=number_not_in_quote ids=[1]\n"
        "2026-12-28T10:05:00.000000000Z WARNING:lifesci_agent.hooks:agent hook denied: code=review_required ids=[]\n"
        "2026-12-28T10:00:06.000000000Z INFO:other\n"
    )
    from datetime import UTC, datetime

    lo = datetime(2026, 12, 28, 10, 0, 0, tzinfo=UTC).timestamp()
    assert dict(t.denial_codes(log, lo, lo + 30)) == {"number_not_in_quote": 1}


def test_pick_trace_prefers_the_longest() -> None:
    a = span("1", "", "claude_code.interaction", 0, 1)
    b = span("2", "", "claude_code.interaction", 0, 9)
    b.trace_id = "B"
    assert t.pick_trace([a, b]) == [b] and t.pick_trace([]) == []


def test_row_and_table() -> None:
    s = t.analyze(example())
    r = t.row("outcome-08", 37.8, s)
    assert r[:3] == ["outcome-08", "37.8", "36.4"] and r[-1] == "-"
    assert t.row("q", 5.0, None)[2] == "no trace"
    md = t.render_markdown([r], {"outcome-08": t.trace_link(s.trace_id)})
    assert md.count("\n") == 2 and "/trace/0123" in md


# ---- Google Cloud Trace source -------------------------------------------------------------


def cloud_payload() -> dict[str, object]:
    def sp(
        sid: str, parent: str, name: str, t0: int, t1: int, **labels: str
    ) -> dict[str, object]:
        return {
            "spanId": sid, "parentSpanId": parent, "name": name, "labels": labels,
            "startTime": f"2026-12-29T10:00:{t0:02d}.500000000Z",
            "endTime": f"2026-12-29T10:00:{t1:02d}.500000000Z",
        }  # fmt: skip

    return {
        "traces": [
            {
                "traceId": "A" * 32,
                "spans": [
                    sp("1", "", "claude_code.interaction", 0, 40, run_id="RUN-1"),
                    sp("2", "1", "claude_code.llm_request", 1, 5, model="m"),
                    sp("3", "1", "claude_code.tool", 5, 30, tool_name="Agent"),
                    sp("4", "3", "claude_code.llm_request", 6, 20, model="m"),
                    sp(
                        "5",
                        "3",
                        "claude_code.tool",
                        8,
                        12,
                        tool_name="mcp__kb__search_literature",
                    ),
                    sp("6", "1", "claude_code.tool", 30, 38, tool_name="Agent"),
                    sp("7", "6", "claude_code.llm_request", 31, 37, model="m"),
                ],
            },
            {
                "traceId": "B" * 32,
                "spans": [sp("9", "", "claude_code.interaction", 0, 9, run_id="RUN-2")],
            },
        ]
    }


def test_cloud_trace_spans_become_spans_with_epoch_seconds() -> None:
    spans = t.spans_from_cloud_trace(cloud_payload())  # type: ignore[arg-type]
    assert len(spans) == 8
    root = next(s for s in spans if s.span_id == "1")
    assert root.end - root.start == pytest.approx(40.0)
    assert root.attrs == {"run_id": "RUN-1"} and root.trace_id == "A" * 32


def test_a_run_is_found_by_its_run_id_label_and_only_that_trace_is_returned() -> None:
    spans = t.spans_from_cloud_trace(cloud_payload())  # type: ignore[arg-type]
    mine = t.traces_for_run(spans, "RUN-1")
    assert {s.trace_id for s in mine} == {"A" * 32} and len(mine) == 7
    assert t.traces_for_run(spans, "nope") == []
    # a prefixed key (a resource attribute stored under a prefix) is found too
    spans[0].attrs = {"g.co/r/x/run_id": "RUN-9"}
    assert t.traces_for_run(spans, "RUN-9")


def test_subagents_are_named_research_if_they_searched_otherwise_review() -> None:
    spans = t.name_subagents(
        t.traces_for_run(t.spans_from_cloud_trace(cloud_payload()), "RUN-1")  # type: ignore[arg-type]
    )
    types = {
        s.span_id: s.attrs.get("subagent_type") for s in spans if s.span_id in "36"
    }
    assert types == {"3": "research", "6": "review"}
    stats = t.analyze(spans)
    assert stats.review_rounds == 1 and round(stats.research_s) == 14
    assert round(stats.review_s) == 6 and round(stats.trace_s) == 40


def test_an_existing_subagent_type_is_kept() -> None:
    s = span(
        "1", "", "claude_code.tool", 0, 5, tool_name="Agent", subagent_type="review"
    )
    assert t.name_subagents([s])[0].attrs["subagent_type"] == "review"


def test_root_presence_shows_lost_spans() -> None:
    spans = t.spans_from_cloud_trace(cloud_payload())  # type: ignore[arg-type]
    mine = t.traces_for_run(spans, "RUN-1")
    assert t.has_root(mine)
    assert not t.has_root([s for s in mine if s.name != "claude_code.interaction"])


def test_cloud_trace_link_names_the_trace_and_project() -> None:
    assert t.cloud_trace_link("abc", "proj") == (
        "https://console.cloud.google.com/traces/explorer;traceId=abc?project=proj"
    )
