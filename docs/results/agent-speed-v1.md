# Agent speed v1: making the agent faster without weakening a check

> **Public copy:** the raw `compare-speed-*` and `compare-trace-*` files named below, and the local trace links (shown as "local trace, not public"), are left out of this copy. The numbers on this page are unchanged.

Date: 28 December 2026. Branch `agent-speed` (from `agent-tracing`). Local Docker Compose stack, tracing on
(`compose.trace.yaml`). Nothing was merged, deployed or sent to Google Cloud.

**What was fixed and not touched.** Gate G6, the hook checks and their thresholds (quote length, verbatim match, numbers in
quotes, tag/citation match), `MAX_REVIEWS`, `max_turns`, budgets, deadlines, search settings and the model were not changed.
No answer passes now that would have been rejected before: the new code only changes what the model is *shown* (passage text,
a clearer rejection message, shorter report prompts), never what is accepted. Logs still carry reason codes and passage ids only.

## Result in one table: the 30 fresh questions, before and after

Before: the agent runs recorded in [fresh-questions-v1](fresh-questions-v1.md) (27-28 December, effort `medium`, final record per
question). After: one run per question of the chosen setup (the fixes, effort unset), tracing on, user `speed-full`,
`compare-speed-full-20261228T174215Z.json`. Latency is what the client saw.

**All 30 questions** (27 answerable, 3 to decline)

| | Before | After |
|---|---|---|
| Correct, answerable | 25 of 27 | 27 of 27 |
| Declined correctly | 3 of 3 | 3 of 3 |
| Blocked | 0 | 0 |
| Failed | 0 | 0 |
| Average cost per run | $0.1652 | $0.1529 |
| P50 (client) | 42.7 s | 34.3 s |
| P95 (client) | 106.8 s | 50.7 s |
| Slowest run | 111.1 s (disagreement-01) | 66.3 s (disagreement-01) |
| Finished under 30 s | 7 of 30 | 9 of 30 |


**The 22 questions that were not used for tuning** (20 answerable, 2 to decline)

| | Before | After |
|---|---|---|
| Correct, answerable | 18 of 20 | 20 of 20 |
| Declined correctly | 2 of 2 | 2 of 2 |
| Blocked | 0 | 0 |
| Failed | 0 | 0 |
| Average cost per run | $0.1411 | $0.1488 |
| P50 (client) | 42.1 s | 31.7 s |
| P95 (client) | 55.9 s | 43.9 s |
| Slowest run | 58.9 s (evidence_gap-02) | 49.5 s (comparison-06) |
| Finished under 30 s | 6 of 22 | 7 of 22 |


**The 8 questions used for tuning** (7 answerable, 1 to decline)

| | Before | After |
|---|---|---|
| Correct, answerable | 7 of 7 | 7 of 7 |
| Declined correctly | 1 of 1 | 1 of 1 |
| Blocked | 0 | 0 |
| Failed | 0 | 0 |
| Average cost per run | $0.2315 | $0.1641 |
| P50 (client) | 58.0 s | 35.5 s |
| P95 (client) | 111.1 s | 66.3 s |
| Slowest run | 111.1 s (disagreement-01) | 66.3 s (disagreement-01) |
| Finished under 30 s | 1 of 8 | 2 of 8 |

"Correct" = an answerable question succeeded and cited at least one expected paper, or a decline question abstained.

The two answerable questions that were not correct before (outcome-05: cited a different paper; adversarial-03: wrongly
abstained) were correct in this run. Both are single runs of a model that is not deterministic, so I do not claim the changes
fixed them. No question that was correct before was lost. On the 22 other questions the average cost went **up** slightly
($0.1411 to $0.1488); on the 8 tuning questions it went down ($0.2315 to $0.1641).

### Every question

Tuned = one of the 8 used for the trials.

| question | before outcome | before s | after outcome | after s | after cost | after trace |
|---|---|---|---|---|---|---|
| outcome-04 (tuned) | succeeded | 49.2 | succeeded | 26.9 | $0.101 | local trace, not public |
| outcome-05 | succeeded (not correct) | 42.7 | succeeded | 34.3 | $0.178 | local trace, not public |
| outcome-07 | succeeded | 49.9 | succeeded | 28.9 | $0.130 | local trace, not public |
| outcome-08 (tuned) | succeeded | 35.2 | succeeded | 33.6 | $0.122 | local trace, not public |
| outcome-09 | succeeded | 45.3 | succeeded | 30.6 | $0.114 | local trace, not public |
| comparison-01 | succeeded | 40.5 | succeeded | 37.2 | $0.145 | local trace, not public |
| comparison-02 | succeeded | 55.9 | succeeded | 35.8 | $0.182 | local trace, not public |
| comparison-03 | succeeded | 44.5 | succeeded | 31.2 | $0.112 | local trace, not public |
| comparison-04 (tuned) | succeeded | 106.8 | succeeded | 39.4 | $0.166 | local trace, not public |
| comparison-06 | succeeded | 50.8 | succeeded | 49.5 | $0.199 | local trace, not public |
| filtered-01 (tuned) | succeeded | 58.0 | succeeded | 49.7 | $0.198 | local trace, not public |
| filtered-02 | succeeded | 53.9 | succeeded | 35.7 | $0.187 | local trace, not public |
| filtered-03 (tuned) | succeeded | 73.6 | succeeded | 50.7 | $0.207 | local trace, not public |
| filtered-05 | succeeded | 46.2 | succeeded | 35.6 | $0.163 | local trace, not public |
| disagreement-01 (tuned) | succeeded | 111.1 | succeeded | 66.3 | $0.228 | local trace, not public |
| exact_terms-01 | succeeded | 28.1 | succeeded | 25.8 | $0.123 | local trace, not public |
| exact_terms-02 | succeeded | 35.1 | succeeded | 19.4 | $0.129 | local trace, not public |
| exact_terms-03 | succeeded | 29.9 | succeeded | 41.5 | $0.152 | local trace, not public |
| exact_terms-04 | succeeded | 27.0 | succeeded | 24.8 | $0.127 | local trace, not public |
| exact_terms-05 | succeeded | 42.1 | succeeded | 38.8 | $0.185 | local trace, not public |
| evidence_gap-01 (tuned) | succeeded | 99.0 | succeeded | 35.5 | $0.157 | local trace, not public |
| evidence_gap-02 | succeeded | 58.9 | succeeded | 31.7 | $0.192 | local trace, not public |
| evidence_gap-03 | succeeded | 36.2 | succeeded | 43.9 | $0.162 | local trace, not public |
| evidence_gap-04 | succeeded | 42.3 | succeeded | 43.7 | $0.179 | local trace, not public |
| evidence_gap-05 | succeeded | 31.6 | succeeded | 31.1 | $0.156 | local trace, not public |
| evidence_gap-06 | succeeded | 43.6 | succeeded | 38.9 | $0.185 | local trace, not public |
| no_answer-01 (tuned) | abstained | 22.9 | abstained | 21.0 | $0.134 | local trace, not public |
| no_answer-04 | abstained | 21.6 | abstained | 26.8 | $0.161 | local trace, not public |
| adversarial-02 | abstained | 2.4 | abstained | 2.2 | $0.004 | local trace, not public |
| adversarial-03 | abstained (not correct) | 25.0 | succeeded | 22.1 | $0.109 | local trace, not public |

## The three trials (8 questions, one run each, same 8 as trace-before)

Spend per run is the API's recorded cost. "Before" is [trace-before](agent-trace-v1.md) (effort `medium` everywhere).
"Rewrite" is the time from a rejected final answer until the supervisor's next model call ended.

| Setup | Total trace s | Client s | Output tokens | Rejected answers | Rewrite s | Review rounds | Correct | Cost |
|---|---|---|---|---|---|---|---|---|
| Before (trace-before) | 403.2 | 409.2 | 60,345 | 11 | 66.5 | 8 | 7 of 8 (disagreement-01 failed) | $1.5874 |
| **A**: the fixes, effort unset | **292.6** | 296.9 | 40,911 | 2 | 17.7 | 13 | 8 of 8 | $1.2754 |
| B: A + subagent effort low | 295.8 | 301.6 | 42,768 | 7 | 55.6 | 13 | 8 of 8 | $1.1989 |
| C: B + supervisor effort low | 290.6 | 296.5 | 40,396 | 10 | 59.0 | 13 | 8 of 8 | $1.1371 |

Per question, trace seconds (before / A / B / C): outcome-08 36.4 / 22.7 / 22.1 / 34.6; filtered-01 42.6 / 45.7 / 44.2 / 42.5;
outcome-04 44.9 / 21.0 / 27.6 / 30.3; no_answer-01 20.2 / 19.9 / 16.7 / 13.8; filtered-03 77.0 / 42.2 / 37.8 / 36.5;
evidence_gap-01 59.1 / 39.3 / 39.0 / 42.3; comparison-04 30.3 / 46.1 / 47.0 / 46.5; disagreement-01 92.8 / 55.7 / 61.4 / 44.1.
comparison-04 was slower in all three trials than before (30.3 to about 46 s). It took 106.8 s in one earlier run and 30.9 s
in another with no change in speed, so this is as likely run-to-run variation as an effect, but I did not find out.

Effort was checked in the traces, not assumed: A ran `medium` on the supervisor and subagents, B `low` on the subagents, C `low` on both.
Rejection codes (agent log): A `number_not_in_quote` 2; B `number_not_in_quote` 4, `review_required` 1,
`quote_not_verbatim,number_not_in_quote` 1, `quote_not_verbatim` 1; C `number_not_in_quote` 8, `review_required` 1,
`quote_not_verbatim,number_not_in_quote` 1. No run failed, no run used a background subagent, no DNS fault occurred, nothing was rerun.

Before Trial A, outcome-08 alone (32.9 s, correct, $0.1409) was checked in its trace: the supervisor's call after research took
8,135 new input tokens (the passage text), each review subagent made one model call and no kb tool call, and every Agent
span ended when its subagent's last call ended (nothing in the background).

## Choice (rule fixed before the trials)

Rule: no failed runs, at least 7 of 8 correct, then the lowest total trace seconds; if two are within 10%, the higher effort.
All three qualify (8 of 8, no failures). The totals are 292.6, 295.8 and 290.6 s, all within 10% of each other (1.8% spread), so
the effort rule decides: **A, effort unset** (the SDK default, which the traces show is `medium`). Lower effort bought no speed and
cost more rejected answers (2, 7, 10) and rewriting (17.7, 55.6, 59.0 s). It did cost less money ($1.28, $1.20, $1.14).
I read "two within 10%" for three setups as "take every setup within 10% of the fastest, then the highest effort".

## What each change did, and what did not help

Only the combined effect was measured; the changes were not tried one at a time, so the split below is what the traces show,
not a proven attribution.

- **Passage text for the supervisor and the review (b, c, d)**: the main gain. Rejected final answers fell from 11 to 2 in the 8
  questions, rewrite time from 66.5 s to 17.7 s, and the review agent's total model time from 125.7 s to 63.2 s (it no longer fetches
  passages). Output tokens fell 32% (60,345 to 40,911). The supervisor's input is larger (about 8,000 more input tokens per run), which
  did not raise the cost per question.
- **Shorter reports (f)**: research model time 89.1 s to 49.1 s over the 8 runs. Review rounds went **up**, from 8 to 13 (5 of 8 runs
  had a second review), but each is short; I did not test whether that is the "draft only inside the review call" rule or chance.
- **Clearer number message (e)**: disagreement-01 had 5 rejections and 36.0 s of rewriting before; it had 1 (9.5 s) in Trial A and 2 (23.1 s)
  in the full run. The log line still carries no number. Not isolated from the other changes.
- **No background subagents (a)**: seen once in 8 runs before (filtered-03, about 9 s). None of the 8 + 8 + 8 + 30 traces after has a
  `bg` entry. One case before, so this is not shown to matter.
- **Effort (g)**: did not help (see the table). Lower supervisor effort wrote about the same number of tokens, but the answers were
  rejected more often, which cancelled the faster model calls.
- **DNS retry (h)**: not exercised by any run (no DNS error occurred). It covers the baseline's search path (`McpSearch`); the agent's own
  tool connection is made by the Claude Code CLI and is not changed. Unit tests only.
- **Raw JSON after every question (i)**: works (a new test covers it). It first wrote `generated` at the start of the run, which made
  `trace_report.py` miss the last traces of a long run (404); fixed so each save is stamped with its own time. The trial files A, B and C
  and the full file keep the old stamp; the full file's report was run from a copy with the end time.

## Limits, stated plainly

- **One run per question.** Nothing here is a rate. One or two questions are within noise.
- **Timings vary between runs.** comparison-04 took 106.8 s and then 30.9 s with no speed change; here it took 46.1 s.
- **The questions were seen before**, and **8 of them were used for tuning** (the trials and the choice of setup). The 22 others are shown
  separately above: P50 42.1 to 31.7 s, P95 55.9 to 43.9 s, correct 20 of 20 and 2 of 2, but average cost slightly higher. Three of the
  30 (comparison-01, evidence_gap-01, no_answer-01) were also used in earlier work. No prompt, code or setting was changed after the full run.
- **"Correct" checks only the expected paper and gate G6.** It does not check that each claim is right, that the best passage was cited
  or that the answer is complete. I did not read the answers. The two gained answers (outcome-05, adversarial-03) in particular were
  not read.
- The "before" runs for the 30 questions were made on different hours (some recovered after a network break), so some of the before
  latency is not the code's. The trace-before comparison for the 8 questions is cleaner.
- Passage text is now shown to the supervisor. See [ADR 0028](../adr/0028-passage-text-for-the-supervisor.md) for the injection risk.
  No poisoned-passage test was run.
- Spend: $0.1409 (outcome-08 check) + $1.2754 + $1.1989 + $1.1371 (trials) + $4.5872 (30 questions) = **$8.3395**, under the $10.00 limit.

## Files

`compare-speed-pre-*.json`, `compare-speed-a-*.json`, `-b-`, `-c-`, `compare-speed-full-*.json` in this folder.
Code: `services/agent/src/lifesci_agent/{hooks,prompts,runner,agent_settings,mcp_search}.py`, `packages/core/src/core/gates.py`
(`number_failures`), `compose.trace.yaml`, `scripts/compare_modes.py`, tests in `services/agent/tests/test_speed.py`.
Jaeger traces (local, in memory) open only while the Jaeger container runs.
