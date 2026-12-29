# Agent trace before the speed fixes, on Google Cloud (gcp-trace-before-v1)

Date: 28 December 2026. Branch `gcp-tracing`, release `r20261228-1336-ef24c17`. Measurement only: no prompt, model, effort, hook, gate or limit was changed.

## What "before" means here

This "before" was measured on **branch `agent-tracing` plus Cloud Trace**, not on the exact images of release `r20261227-1309-93ecbf1`. Differences between the two, read from the code:

- the evaluation-only quote-first baseline (refused on Cloud Run, off by default; the standard baseline sends the same model request as 93ecbf1, `test_baseline_request_unchanged.py`);
- a behaviour-neutral rewrite of `ui/messages.py` (the ui was **not** rebuilt, so it does not run);
- package descriptions and READMEs;
- the tracing code, the collector sidecar and the always-on CPU of the agent service;
- the api's `run finished` log line, which now also carries mode, latency and cost.

The source inside the old live agent and api images equals commit 93ecbf1 except line endings, two empty folders and the design blueprint (private) PDF that `.dockerignore` excludes.

## Sample

9 finished runs from 8 questions, asked once each through a recruiter link, in the live app (public ui, then api, agent, mcp). `disagreement-01` failed the first time (4 final answers rejected, ended after 9 turns, cost $0.41) and was asked again 5 minutes later (`disagreement-01-retry`); that one succeeded. The dashboard therefore counts **9** finished runs, not 8. Small sample: it shows what happens, not how often. Total Claude cost of the 9 runs: $1.90 (from the api's own cost field).

## Laptop against Google Cloud (seconds)

| question | laptop client_s | laptop trace_s | Google Cloud client_s | Google Cloud trace_s | cold start |
|---|---|---|---|---|---|
| outcome-08 | 37.8 | 36.4 | 61.3 | 53.9 | no |
| filtered-01 | 43.6 | 42.6 | 87.2 | 86.3 | yes (agent) |
| outcome-04 | 45.5 | 44.9 | 41.4 | 34.1 | no |
| no_answer-01 | 20.8 | 20.2 | 21.9 | 20.8 | no |
| filtered-03 | 77.6 | 77.0 | 37.2 | 36.3 | no |
| evidence_gap-01 | 59.6 | 59.1 | 43.1 | 42.1 | no |
| comparison-04 | 30.9 | 30.3 | 42.4 | 41.5 | no |
| disagreement-01 | 93.4 | 92.8 | 101.7 | 100.8 | no |
| disagreement-01-retry | - | - | 61.4 | 60.5 | no |

`client_s` is what the caller saw (on Google Cloud: the api's time from `started_at` to the final status). `trace_s` is the root span. The laptop run had no `disagreement-01-retry`. A cold start is judged from Cloud Run's "Starting new instance" events in the 90 s before the run's start; the api, mcp and ui had none in the window, the agent had one (for `filtered-01`).

Exact times, no buckets: client time P50 43.1 s and P95 95.9 s over the 9 runs (laptop, 8 runs: P50 44.5 s, P95 87.9 s). The dashboard's P95 is estimated from buckets and is not used here.

## The Google Cloud table (same columns as the laptop table)

| question | client_s | trace_s | research | review | supervisor | tools | idle | calls | out_tok | rejects | rewrite | reviews | effort | bg | cold start |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| outcome-08 | 61.3 | 53.9 | 10.7 | 21.5 | 15.1 | 6.4 | 0.7 | 14 | 6792 | 0 | 0.0 | 2 | medium | - | no |
| filtered-01 | 87.2 | 86.3 | 36.8 | 13.6 | 33.6 | 2.9 | 0.5 | 20 | 11489 | 1 | 8.1 | 2 | medium | - | yes (agent) |
| outcome-04 | 41.4 | 34.1 | 8.0 | 9.7 | 15.4 | 0.7 | 0.5 | 10 | 4215 | 1 | 4.1 | 1 | medium | - | no |
| no_answer-01 | 21.9 | 20.8 | 8.9 | 2.0 | 8.5 | 2.5 | 0.3 | 9 | 1847 | 1 | 2.3 | 1 | medium | - | no |
| filtered-03 | 37.2 | 36.3 | 15.3 | 7.8 | 12.0 | 1.3 | 0.3 | 10 | 5210 | 0 | 0.0 | 1 | medium | - | no |
| evidence_gap-01 | 43.1 | 42.1 | 18.2 | 9.3 | 13.7 | 1.6 | 0.4 | 12 | 5292 | 1 | 3.5 | 1 | medium | - | no |
| comparison-04 | 42.4 | 41.5 | 8.1 | 10.4 | 22.4 | 1.0 | 0.3 | 10 | 6136 | 1 | 9.0 | 1 | medium | - | no |
| disagreement-01 | 101.7 | 100.8 | 38.8 | 15.7 | 44.2 | 3.8 | 0.5 | 20 | 16386 | 4 | 25.3 | 2 | medium | - | no |
| disagreement-01-retry | 61.4 | 60.5 | 13.9 | 20.4 | 25.3 | 1.7 | 0.4 | 16 | 8821 | 1 | 8.4 | 2 | medium | - | no |

Columns as in [agent-trace-v1.md](agent-trace-v1.md). Trace links are not committed.

## Checks

- All 9 traces were found by their run id and all 9 hold their root `claude_code.interaction` span, so no spans were lost.
- Dashboard counts (metric `lifesci_runs_finished`): 9 = 7 succeeded + 1 abstained + 1 failed, all agentic. Latency and cost distributions hold 9 samples each. Rejected final answers by code: number_not_in_quote 6, quote_not_verbatim 2, review_required 1 (9 in all). The traces show 10 rejected final answers; the metric takes the first code of a line that lists two, and a line with a code outside the five is not counted, so a one-off difference is expected.
- `outcome-08` (first question) shows 7.4 s between the caller's time and the root span; `outcome-04` shows 7.3 s; the other seven runs show 0.9 to 1.1 s. Neither coincides with a logged instance start; the cause is not established.
- Subagents have no `subagent_type` here (tool details are off by design); the report calls one "research" if it used `search_literature`, otherwise "review".

## Reading

Same shape as on the laptop: model time dominates, retrieval tools are 1 to 6 s, and rejected final answers add rewrite time (25 s in the failed `disagreement-01`). Slower than the laptop on 5 of the 8 shared questions (the failed `disagreement-01` included) and faster on 3 (`outcome-04`, `filtered-03`, `evidence_gap-01`); the differences between single runs are as large as the differences between laptop and cloud. Review rounds reached 2 in four runs (`reviews` column). Nothing here is a rate.

## Corrections (added 29 December 2026; the text above is left as written)

1. **"The metric takes the first code of a line that lists two" is wrong.** The metric's filter needed a space or the end of the line right after the first code, so a line with two codes joined by a comma (for example `code=quote_not_verbatim,number_not_in_quote`) was dropped, not counted under its first code. That is the most likely reason for 10 rejections in the traces and 9 in the metric. The "after" run has such a line in `disagreement-01` ([gcp-trace-after-v1.md](gcp-trace-after-v1.md)). From the next release such a line counts once, under its first code. I could not find which "before" run held the two-code line.
2. **The cold-start label for `filtered-01` is not supported by the logs.** No agent instance started in the window the page names, and `filtered-01` ran on an agent instance that was already running (a new one started 4 s before the question was accepted, but it did not serve it). The first runs on a new agent instance were `outcome-08` and `outcome-04`, which are the two runs with the extra 7 s. [gcp-trace-after-v1.md](gcp-trace-after-v1.md) keeps `filtered-01` marked as cold in both rounds so as not to hide any run, and says so.
3. **Median:** from the exact `latency_ms` values the P50 of the 8 first tries is 42.7 s (42.7495), not 42.8 s. The P95 is 96.6 s. The 9-run median on this page (43.1 s) includes the repeated `disagreement-01` and is a different number.
