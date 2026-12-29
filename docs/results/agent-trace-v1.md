# Agent trace v1: where the time goes in agentic runs

> **Public copy:** the raw `compare-speed-*` and `compare-trace-*` files named below, and the local trace links (shown as "local trace, not public"), are left out of this copy. The numbers on this page are unchanged.

Date: 28 December 2026. Branch `agent-tracing`. Measurement only: no prompt, model, effort, hook, gate,
limit or search setting was changed. Tracing is local: `compose.trace.yaml` (Jaeger 2.23.0 plus Claude Code's
OpenTelemetry traces in the agent container), and `scripts/trace_report.py` reads the traces back (free, no model call).

**Sample size.** 8 questions, one run each, one model setting (effort `medium` on every call). This is a small
sample: it shows what happens and roughly how big it is, not how often. Nothing here is a rate.

**Spend.** $1.5874 in total ($0.1220 for the first question, $1.4654 for the other seven), under the $3.00 limit.
No question was rerun.

## The table

Seconds of wall-clock time. Overlapping spans are merged, so nothing is counted twice. `client_s` is the time the
caller saw. `trace_s` is the root `claude_code.interaction` span. `research`, `review` and `supervisor` are model-call
time of that agent; `tools` is retrieval tool time (all of the subagents' tool calls). `idle` is time inside the trace
covered by no model call and no tool. `rewrite` is the time from each rejected final answer until the supervisor's next
model call ended. `reviews` is the number of review rounds. `bg` names a subagent that was still working after its Agent
span ended. The trace links open only while Jaeger is running (it keeps traces in memory).

| question | client_s | trace_s | research | review | supervisor | tools | idle | calls | out_tok | rejects | rewrite | reviews | effort | bg | trace |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| outcome-08 | 37.8 | 36.4 | 7.9 | 10.5 | 16.1 | 1.6 | 0.3 | 10 | 5267 | 1 | 4.5 | 1 | medium | - | local trace, not public |
| filtered-01 | 43.6 | 42.6 | 9.1 | 15.1 | 16.5 | 2.1 | 0.4 | 10 | 5811 | 0 | 0.0 | 1 | medium | - | local trace, not public |
| outcome-04 | 45.5 | 44.9 | 7.9 | 11.1 | 24.6 | 1.4 | 0.5 | 13 | 6556 | 2 | 12.6 | 1 | medium | - | local trace, not public |
| no_answer-01 | 20.8 | 20.2 | 5.4 | 7.2 | 6.3 | 1.6 | 0.3 | 11 | 2255 | 1 | 1.8 | 1 | medium | - | local trace, not public |
| filtered-03 | 77.6 | 77.0 | 24.8 | 27.3 | 31.1 | 4.0 | 0.3 | 17 | 13636 | 1 | 2.8 | 1 | medium | research | local trace, not public |
| evidence_gap-01 | 59.6 | 59.1 | 11.4 | 19.5 | 27.2 | 1.8 | 0.4 | 12 | 8588 | 1 | 8.8 | 1 | medium | - | local trace, not public |
| comparison-04 | 30.9 | 30.3 | 8.3 | 10.4 | 10.8 | 1.1 | 0.3 | 9 | 3907 | 0 | 0.0 | 1 | medium | - | local trace, not public |
| disagreement-01 | 93.4 | 92.8 | 14.2 | 24.5 | 52.0 | 2.3 | 0.6 | 15 | 14325 | 5 | 36.0 | 1 | medium | - | local trace, not public |

Every call used effort `medium`. Each run also made one small `claude-haiku-5-5` call at the start (about 1 s,
alongside the supervisor's first call); it is included in `calls` and not in any column of its own.

## Step 1 evidence: the saved runs from 27-28 December

Saved before the agent container was recreated. The agent log covered 27 Dec 23:30 UTC to 28 Dec 00:24 UTC,
which includes every agentic run in `compare-fresh-agent-*.json`. All 20 `agent hook denied` lines in it fell inside
a run (none unmatched). Tool time comes from `app.run_events`.

Denials by code: `number_not_in_quote` 18, `quote_not_verbatim,number_not_in_quote` 1, `review_required` 1.
10 of the 34 runs below had at least one denial.

| run set | question | client s | tool calls | tool s | final answers rejected (codes) |
|---|---|---|---|---|---|
| recovered | outcome-04 | 49.2 | 10 | 1.6 | 3 {'number_not_in_quote': 3} |
| recovered | outcome-05 | 42.7 | 8 | 14.0 | 1 {'number_not_in_quote': 1} |
| recovered | outcome-07 | 49.9 | 8 | 2.3 | 0  |
| recovered | outcome-08 | 35.2 | 4 | 1.5 | 0  |
| recovered | outcome-09 | 45.3 | 5 | 1.0 | 0  |
| recovered | comparison-01 | 40.5 | 5 | 1.1 | 0  |
| recovered | comparison-02 | 55.9 | 13 | 3.5 | 0  |
| recovered | comparison-03 | 44.5 | 10 | 2.6 | 0  |
| recovered | comparison-04 | 106.8 | 18 | 3.6 | 3 {'number_not_in_quote': 3} |
| recovered | comparison-06 | 50.8 | 12 | 2.2 | 0  |
| recovered | filtered-01 | 58.0 | 12 | 14.8 | 1 {'number_not_in_quote': 1} |
| recovered | filtered-02 | 53.9 | 15 | 2.6 | 0  |
| recovered | filtered-03 | 73.6 | 16 | 3.1 | 2 {'number_not_in_quote': 2} |
| recovered | filtered-05 | 120.1 | 19 | 4.2 | 0  |
| recovered | disagreement-01 | 111.1 | 23 | 4.8 | 3 {'quote_not_verbatim,number_not_in_quote': 1, 'number_not_in_quote': 2} |
| recovered | exact_terms-01 | 120.2 | 2 | 1.6 | 0  |
| recovered | exact_terms-03 | 120.7 | 2 | 2.8 | 0  |
| recovered | exact_terms-04 | 120.1 | 2 | 12.3 | 0  |
| rerun | filtered-05 | 46.2 | 11 | 1.7 | 0  |
| rerun | exact_terms-01 | 28.1 | 5 | 0.6 | 0  |
| rerun | exact_terms-02 | 35.1 | 8 | 1.5 | 0  |
| rerun | exact_terms-03 | 29.9 | 8 | 1.2 | 0  |
| rerun | exact_terms-04 | 27.0 | 5 | 1.1 | 1 {'number_not_in_quote': 1} |
| rerun | exact_terms-05 | 42.1 | 14 | 1.3 | 0  |
| rerun | evidence_gap-01 | 99.0 | 15 | 1.7 | 4 {'number_not_in_quote': 4} |
| rerun | evidence_gap-02 | 58.9 | 21 | 1.8 | 0  |
| rerun | evidence_gap-03 | 36.2 | 10 | 1.8 | 0  |
| rerun | evidence_gap-04 | 42.3 | 7 | 1.7 | 0  |
| rerun | evidence_gap-05 | 31.6 | 11 | 1.8 | 0  |
| rerun | evidence_gap-06 | 43.6 | 9 | 1.1 | 1 {'number_not_in_quote': 1} |
| rerun | adversarial-03 | 25.0 | 10 | 1.6 | 0  |
| rerun-declines | no_answer-01 | 22.9 | 12 | 4.2 | 1 {'review_required': 1} |
| rerun-declines | no_answer-04 | 21.6 | 10 | 1.5 | 0  |
| rerun-declines | adversarial-02 | 2.4 | 0 | 0.0 | 0  |

Totals over 34 runs: client time 1890 s, tool time 104.3 s (5.5%). 5 runs that timed out at 120 s with no tool call recorded are left out.

Tools were about 5% of client time in the old runs and about 4% in the new traces, so both sets agree that the
retrieval tools are not where the time goes.

## Answers

**a) Time spent rewriting after a rejected final answer, and the reason codes.**
66.5 s of the 403.2 s trace time (16%). 11 final answers were rejected across the 8 runs (6 of the 8 runs had at
least one). Reason codes from the agent log, matched to the traces by time (11 lines, the same 11 rejections):
`number_not_in_quote` 8, `tag_citation_mismatch,number_not_in_quote` 1, `review_required` 2.
Per run: disagreement-01 5 rejections and 36.0 s of rewriting; outcome-04 2 and 12.6 s; evidence_gap-01 1 and 8.8 s;
outcome-08 1 and 4.5 s; filtered-03 1 and 2.8 s; no_answer-01 1 and 1.8 s; filtered-01 and comparison-04 none.
A rewrite costs 8.4 to 9.8 s each when the answer is long (1.4k to 1.8k output tokens), because the supervisor writes
the whole answer again. In disagreement-01 the same passage (606) was named in all 5 rejections
(`number_not_in_quote` ids `[579, 606, 610]`, `[579, 606]`, `[606]`, `[606]`, `[606]`); the run ended `failed` with 8 turns
and no answer, after 92.8 s. The deny message says which passage ids are affected but not which number.
The 2 `review_required` rejections (no_answer-01, filtered-03) were the supervisor trying to give a final answer before
review.

**b) Did research or review run in the background, and did that add turns?**
Seen once in 8 runs: filtered-03, research. The first research Agent span lasted 0.02 s while that subagent kept working
until 19.8 s (its last model call ran 7.6 s to 19.8 s). The supervisor then tried a final answer (rejected,
`review_required`, at 7.5 s), then started a second research subagent at 10.3 s, which ran to 28.4 s. So research ran twice
(the only run with 2 research calls), the run used 7 turns and 17 model calls against 4 to 6 turns and 9 to 13 model calls in
the six other runs (disagreement-01 had 8 turns and 15 calls), and research ended at 28.4 s where a single run ends near 10 to 18 s. About
9 s of that run is the second research pass (research ended at 28.4 s instead of 19.8 s). No `background_subagent` denial appears in the log for this run, so the
hook that denies `run_in_background` did not see the flag. How the first call became a background run is not seen in the
trace. Review never ran in the background (8 review rounds, 1 per run, all foreground).

**c) Which is largest?**
Supervisor writing: 184.5 s (46% of trace time), then review 125.7 s (31%), research 89.1 s (22%), tools 15.8 s (4%).
The shares add to 104% because model calls of different agents overlap in time (the supervisor and the research subagent in filtered-03, and the small haiku call); idle time is 3.0 s (1%). The time outside the trace
(client_s minus trace_s) was 0.5 to 1.4 s per question.
Time follows output tokens, not tool calls: across the 8 runs the correlation between output tokens and trace time is
0.99, about 5.5 ms per output token (roughly 180 tokens a second). The review subagent's last call is its biggest
(3 to 19 s, 400 to 3,300 tokens) and the research subagent's last call is the same (3 to 13 s, 450 to 1,950 tokens):
each writes its report, and then the supervisor writes the answer again.

**d) What do the slow questions have that the fast ones do not?**
Slow: disagreement-01 (92.8 s), filtered-03 (77.0 s), evidence_gap-01 (59.1 s). Fast: no_answer-01 (20.2 s),
comparison-04 (30.3 s), outcome-08 (36.4 s). The slow ones have 8.6k to 14.3k output tokens against 2.3k to 5.3k, and
each had a rejected final answer with a rewrite (36.0 s, 2.8 s plus a second research pass, and 8.8 s). Most of their extra rounds with the model are
rewrite rounds after a rejection, which supports the first suspicion (8 turns against 4 or 5), but the cause is the
rejection loop and, in one run, a second research pass, not extra tool calls. The review subagent also writes more on
the slow questions (2.7k and 3.3k tokens in its last call on two of the three slow ones, against 400 to 1.7k on the other six runs).
Not seen: a slow question whose time went to tools, to waiting outside the trace, or to the model's effort level.

## Fixes to consider, in order of expected seconds saved (not built)

1. **Make number rejections cheaper to fix.** Rewrites were 66.5 s of 403.2 s (about 8 s a question on average, 36 s
   in the worst run). Name the offending number and show the passage's quote in the deny message, so the model fixes it
   in one round instead of repeating passage 606 four times. Expected: most of the 36 s in disagreement-01 and some of
   the 12.6 s and 8.8 s elsewhere, about 3 to 5 s a question on average. A code-side check the supervisor can call on a
   draft before it submits would let it test cheaply, but each retry still costs a full rewrite.
2. **Shorten the subagents' reports.** The research and review subagents' model time is 22% and 31% of the time between them;
   at 5.5 ms a token, halving the reports' length would save roughly 5 to 15 s a question, most on the slow ones. This
   touches prompts, so it needs its own evaluation of citation quality.
3. **Stop premature final answers and background research.** `review_required` happened in 2 of 8 runs (1.8 s and 2.8 s)
   and the background plus second research pass cost about 9 s in one of 8. Expected about 1 to 2 s a question on average,
   but it removes the largest single-run detour. First find out how the research call became a background run.
4. Not worth doing: tool latency (4% of the time) and the time outside the trace (under 1.5 s).

The per-turn count and the rewrite figures are measured; the savings in the list are estimates from this sample and
have not been tested.

## Files

- `compose.trace.yaml`, `evals/src/evals/trace_report.py`, `scripts/trace_report.py`, tests in
  `evals/tests/test_trace_report.py` and `services/agent/tests/test_tracing_local_only.py`.
- Raw comparison files: `docs/results/compare-trace-one-20261228T155648Z.json` and
  `docs/results/compare-trace-before-20261228T160638Z.json`. Raw traces are not stored in Git; the test fixture
  `evals/tests/fixtures/trace_outcome08.json` is one trace trimmed to the attributes the report reads (no prompt text).
