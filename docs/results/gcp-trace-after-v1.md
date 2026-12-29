# Agent trace after the speed fixes, on Google Cloud (gcp-trace-after-v1)

Date: 28 December 2026. Branch `release-speed`, release `r20261228-1650-04be5a7` (agent, api, ui and mcp rebuilt; ingestion kept its digest). Measurement only: no prompt, model, effort, hook, gate or limit was changed after the build. The live digests were compared with the Terraform plan and all matched.

## Rules for this comparison (fixed before the "after" run)

- Only first tries count in both rounds. A failed first try counts, with its time. The second `disagreement-01` run of the "before" round is left out.
- Same source and method in both rounds: the api's `latency_ms` in the `run finished` log line, linear interpolation for percentiles (numpy default).
- Cost is the api's `cost_usd`. Rejected answers are the agent's `agent hook denied` lines. Review rounds and output tokens come from the Cloud Trace report (`scripts/trace_report.py --source gcp`).

Check of the "before" numbers: from the exact `latency_ms` values, P95 is **96.6 s** (matches the brief). P50 is **42.7 s** (42.7495). The brief's 42.8 comes only from rounding the inputs to 0.1 s first. This page uses the exact values.

## Sample

Before: 8 first tries (7 succeeded or abstained, 1 failed). After: 8 questions asked once each, through a new recruiter link, in the same order, none repeated. All 8 finished: 7 succeeded, 1 abstained (`no_answer-01`), 0 failed. 8 of 8 traces have their root span.

## Table per question

Times in seconds (api `latency_ms`). Cost in US dollars. "Rejected" is rejected final answers; "reviews" is review rounds seen in the trace.

| question | before | after | difference | status before → after | rejected before → after | reviews before → after | out tokens before → after | cost before → after | cold start (before / after) |
|---|---|---|---|---|---|---|---|---|---|
| outcome-08 | 61.3 | 83.4 | +22.1 | succeeded → succeeded | 0 → 0 | 2 → 1 | 6792 → 3175 | 0.185 → 0.121 | yes / yes |
| filtered-01 | 87.2 | 45.1 | −42.1 | succeeded → succeeded | 1 → 1 | 2 → 2 | 11489 → 6774 | 0.312 → 0.158 | yes* / no |
| outcome-04 | 41.4 | 20.9 | −20.5 | succeeded → succeeded | 1 → 1 | 1 → 1 | 4215 → 3004 | 0.096 → 0.096 | yes / no |
| no_answer-01 | 21.9 | 14.2 | −7.7 | abstained → abstained | 1 → 1 | 1 → 1 | 1847 → 1625 | 0.165 → 0.141 | no / no |
| filtered-03 | 37.2 | 50.2 | +13.1 | succeeded → succeeded | 0 → 1 | 1 → 2 | 5210 → 6329 | 0.163 → 0.187 | no / yes |
| evidence_gap-01 | 43.1 | 41.0 | −2.1 | succeeded → succeeded | 1 → 0 | 1 → 2 | 5292 → 5936 | 0.189 → 0.228 | no / no |
| comparison-04 | 42.4 | 40.4 | −2.0 | succeeded → succeeded | 1 → 2 | 1 → 2 | 6136 → 6017 | 0.156 → 0.159 | no / no |
| disagreement-01 | 101.7 | 54.0 | −47.7 | **failed** → succeeded | 4 → 1 | 2 → 2 | 16386 → 7333 | 0.413 → 0.232 | no / no |

Cold start: a "Starting new instance" event of the agent or mcp close to the run, or the first run served by a new agent instance (this includes the extra 6 to 7 s that the first run on a new agent process needs; see the notes). Before: `outcome-08` and `outcome-04` were the first runs on their agent instance; `filtered-01` is marked * because the old page labelled it cold (an agent instance started 4 s before it, but the logs show it ran on an older instance). After: `outcome-08` arrived while its agent instance was being started (the trace starts 56 s after the api's start: the instance needed about 41 s to start, then the usual extra seconds); `filtered-03` was the first run on the second instance (5.7 s before its trace starts). The mcp started one new instance during the first run.

Rejected answers: 7 in the "after" round by the agent log and by the traces (before: 10 by the traces, 9 by the metric).

## Totals and percentiles (first tries, api `latency_ms`)

| | before | after | difference |
|---|---|---|---|
| **All 8 runs** | | | |
| total time | 436.2 s | 349.3 s | −87.0 s (−20%) |
| P50 | 42.7 s | 43.1 s | +0.3 s |
| P95 | 96.6 s | 73.1 s | −23.5 s |
| slowest | 101.7 s (`disagreement-01`, failed) | 83.4 s (`outcome-08`, cold) | −18.3 s |
| **Without the 4 questions that had a cold start in either round** (`outcome-08`, `filtered-01`, `outcome-04`, `filtered-03`; 4 runs left) | | | |
| total time | 209.1 s | 149.6 s | −59.5 s (−28%) |
| P50 | 42.7 s | 40.7 s | −2.0 s |
| P95 | 92.9 s | 52.0 s | −40.9 s |
| slowest | 101.7 s | 54.0 s | −47.7 s |

Other totals (8 runs): output tokens 57,367 → 40,193 (−30%); cost $1.679 → $1.322 (−21%); rejected answers 9 → 7 (traces: 10 → 7); review rounds 11 → 13.

The "before" total cost here is $1.68 for the 8 first tries; the earlier page's $1.90 included the repeated `disagreement-01` ($0.22).

## Correct answers

By the `compare_modes` rule: an answerable question is correct if the run succeeded and cited at least one expected PMCID; a question that should be abstained from is correct only if the run abstained.

- **What the logs show:** `no_answer-01` abstained in both rounds, so it is correct in both. Of the 7 answerable questions, 6 succeeded before (`disagreement-01` failed, so it is wrong) and all 7 succeeded after.
- **What the logs cannot show:** which PMCIDs each answer cited. The answer text is not in the logs or the traces, so the "cited an expected PMCID" half of the rule is **not checked here**. Status-level result: 6 of 8 before, 8 of 8 after. The expected PMCIDs are in `evals/golden_v1.jsonl`. **This was not checked on the live runs**, in either round, and the page makes no claim about it.

## What to read from this

- 8 questions, one run each. P95 over 8 values is close to the slowest single run (it is 95% of the way from the 7th to the 8th value), so it says little. The 30-question laptop test (agent-speed-v1) stays the main evidence for the speed change.
- The total time is lower (−20%) and so are tokens and cost, and the one failed run before succeeded after. But P50 did not move (42.7 s → 43.1 s): the improvement is in the slow tail, mostly `disagreement-01` and `filtered-01`, not in the typical run.
- The slowest "after" run was a real cold start (about 56 s before the agent started the question). Cold starts are a property of scale-to-zero, not of the speed changes, and the two rounds met them on different questions. Without the cold-start questions the comparison is only 4 runs against 4.
- Review ran in all 8 "after" runs (1 or 2 rounds each, 2.2 to 12.4 s of review time). Rejections still happen in 6 of 8 runs; the speed changes did not remove them.

## Notes from the read-only checks

- The 6 to 7 s gap before the trace starts on the first run of a new agent instance is real in both rounds; its component is not established.
- The metric `lifesci_runs_finished` rejection filter drops a line with two reason codes joined by a comma. The "after" log has exactly such a line (`quote_not_verbatim,number_not_in_quote`, in `disagreement-01`), so the tenth "before" rejection is very probably the same kind of line.
- **Status panel and review (updated 29 December 2026):** when this "after" round was measured, the panel showed a "reviewing" stage only when a `validate_citation` tool call happened, and review usually made none, so the stage was missing from the panel although review ran (this was a display gap, not a skipped review). Release `r20261228-1904-f981d22` shows "reviewing" when the review subagent starts. It was checked in the live app on a kidney question: planning, searching, two `search_literature` calls, reviewing, drafting, answered.
