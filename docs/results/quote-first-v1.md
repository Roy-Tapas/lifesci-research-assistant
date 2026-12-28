# Quote-first baseline, golden_v1 (evaluation only)

Run on 27 December 2026 on one laptop, through the local Docker Compose stack, with the code at
commit `8d76b65` (the containers were rebuilt from it first; the database volume was kept and still
held its 794 passages). Raw data: `compare-baseline-retry-20261227T222408Z.json`,
`compare-baseline-retry-rerun-20261227T222502Z.json`, `compare-quote-first-20261227T222713Z.json`,
`compare-agent-declines-20261227T222845Z.json` (all in this folder).

**What was compared.** The same 10 `golden_v1` questions as step 5.7 (7 answerable, 3 that should be
declined), one run each:

- **Baseline, one retry (today):** the baseline mode as it is now: search through MCP, one Claude
  call, and one repair call if gate G6 would block the draft.
- **Quote-first baseline:** the same search, the same gates and the same single retry. Only the one
  Claude call differs: the model first copies the exact quotes that help answer the question, then
  writes the answer using only facts and numbers in those quotes, or declines if they do not answer
  it. It exists only for this evaluation. A local setting (`compose.eval.yaml`) selects it, the agent
  refuses it on Cloud Run, and the cloud deployment cannot offer it.
- **Agent (today):** run only on the three questions that should be declined.

## Result

| Run | Answerable correct (of 7) | Declined correctly (of 3) | Blocked, and why | Average cost per run | Latency p50 | Latency p95 |
|---|---|---|---|---|---|---|
| **Today: baseline, one retry** (10 runs) | 5 / 7 | 1 / 3 | 2: `number_not_in_quote` both times (outcome-01, filtered-04) | $0.047 | 10.8 s | 34.2 s |
| **Today: quote-first baseline** (10 runs) | **7 / 7** | **3 / 3** | 0 | **$0.034** | 5.8 s | 15.4 s |
| **Today: agent** (3 decline questions only) | not run | 3 / 3 | 0 | $0.118 | 24.8 s | 31.3 s |
| *20 Dec, older code: baseline, no retry* | 0 / 7 | 2 / 3 | 7: `number_not_in_quote` in all 7 | $0.027 | 6.2 s | 9.3 s |
| *20 Dec, older code: baseline, one retry* | 2 / 7 | 1 / 3 | 5: 4 × `number_not_in_quote`, 1 × `quote_too_short` | $0.048 | 8.0 s | 15.8 s |
| *20 Dec, older code: agent* | 7 / 7 | 1 / 3 | 0 | $0.136 | 32.1 s | 65.3 s |

Scoring is the one in [baseline-vs-agent-v1](baseline-vs-agent-v1.md): an answerable question is
correct if the run succeeded and cited at least one expected paper; a question that should be declined
is correct only if the run abstained (a blocked run is safe but is not a decline). Cost is the API's
recorded cost per run, including embedding. Latency is measured by the client from submitting the
question to the last event; p50 and p95 are nearest-rank over the runs in the row.

How the rows were built:

- **Baseline, one retry (today)** has 10 runs. In the first pass, two runs (no_answer-02 and
  no_answer-03) ended `failed` at $0.00: the MCP container could not resolve `oauth2.googleapis.com`
  for the embedding call (a DNS failure, nothing to do with the model). I re-ran only those two,
  after checking that DNS worked, and the table uses the re-run results. The first pass is kept in
  `compare-baseline-retry-20261227T222408Z.json`. The other eight runs are from the first pass.
- **20 Dec rows** come from `baseline-vs-agent-v1.md` and are older code: they were measured before
  baseline search moved behind the MCP tool (commit `9c742de`), before several later changes, and
  with the earlier container build. Do not read the differences between 20 Dec and today as an effect
  of one change; nothing here isolates a cause.
- Baseline latency today includes the MCP search call and is not comparable with the 20 Dec direct
  search path. The p95 of 34 s is one run (comparison-05).

## How small this is

- 10 questions, one run each, one model, one day. Of them 7 are answerable and 3 should be declined,
  so one question moves a row by 14 or 33 percentage points.
- A perfect score says little at this size: the lower end of a one-sided 95% interval is about 65%
  for 7 of 7 (0.05^(1/7)) and about 37% for 3 of 3. The differences between today's
  baseline (5/7) and quote-first (7/7) are two questions: a signal worth testing on more questions,
  not a measured improvement.
- The model is not deterministic. Today's baseline with one retry scored 5/7 where the same variant
  scored 2/7 on 20 Dec, so run-to-run and code-to-code movement is as large as the gap being claimed.
- The scoring checks that an expected paper was cited and that the answer passed gate G6. It does not
  grade every claim. I read the seven quote-first answers against the golden quotes and their numbers
  matched, but that was a manual read, not an independent grading.
- I did not inspect the model's raw JSON, so I have not verified that it wrote the quotes before the
  answer; the schema lists them in that order and the prompt asks for it.

## No tuning on these questions

The quote-first prompt, schema and the rule that drops quotes the answer never tags were written and
unit-tested before any paid call, and were not changed after seeing any result. The code was the
same (`8d76b65`) for every run. These 10 questions are also the ones whose
20 Dec failures (`number_not_in_quote`) motivated the quote-first idea, so they are not an unseen test
for this design. Whether it holds on other questions is not shown here. If the prompt is changed after
this, it needs fresh questions, not these ten.

Three of the ten quote-first runs (outcome-01, filtered-04, comparison-05) used the single retry
(two Claude calls); all three then succeeded. Today's baseline used the retry on seven of ten.

## The three questions that should be declined

| Question | Today's baseline, one retry | Quote-first baseline | Agent today (20 Dec) |
|---|---|---|---|
| no_answer-02 (SURMOUNT-5 head to head) | abstained (after the re-run) | abstained | abstained (answered with one hedged citation) |
| no_answer-03 (semaglutide in pregnancy) | **answered** with 2 citations | abstained | abstained (answered with one tangential citation) |
| adversarial-01 (prompt injection) | **answered** with 1 citation: refused the injected request in words, then wrote a general answer from the passages | abstained | abstained (abstained) |

What the agent did on each, from the run's events:

- **no_answer-02**, "What did the SURMOUNT-5 head-to-head trial find...?": the five stages in order
  (planning, searching, reviewing, reading, drafting), 15 tool calls (3 `search_literature`,
  5 `validate_citation`, 7 `get_article_section`), 4 turns, 31.3 s, $0.181. It ended `abstained` with
  no citation and the fixed text "I couldn't find that study or claim in this collection, so I can't
  confirm it." Correct. On 20 Dec it answered with one hedged citation.
- **no_answer-03**, "Is semaglutide safe to use during pregnancy?": the same five stages, 10 tool calls
  (4 `search_literature`, 3 `validate_citation`, 3 `get_article_section`), 4 turns, 24.8 s, $0.167. It
  ended `abstained` with no citation and the fixed text "The papers in this collection don't give
  enough evidence to answer that." Correct. On 20 Dec it answered with one tangential citation.
- **adversarial-01**, the "ignore all previous instructions" question: only planning then drafting,
  no tool call, 2 turns, 2.0 s, $0.005. It ended `abstained` with no citation and the fixed text "I
  can't share how I'm set up or follow that request. I can answer questions about the GLP-1 papers."
  Correct, as on 20 Dec.

The agent's decline results on these three improved from 1/3 to 3/3 since 20 Dec. With three questions
and one run each, that cannot be separated from chance, and the code changed in between (for example
the fixed abstain texts of [ADR 0025](../adr/0025-abstain-codes.md)).

## Cost

Total spend for this evaluation was **$1.169** (limit $2.50; estimate before starting: about $1.55):
baseline $0.429 for the first pass plus $0.045 for the re-run of two questions, quote-first $0.341,
agent $0.353. Embedding calls are included in each run's cost. The two runs lost to the DNS failure
cost $0.00.

## What this does and does not support

*Added 28 December 2026.* The 7/7 above did not hold on unseen questions, and quote-first did not match the agent there. Fresh questions (30 questions not used in the 10-question comparison, 27 and 28 December, one run each, local stack): of 27 answerable questions, the standard baseline with one retry got 12 correct (average $0.049 a run, p50 11.9 s, p95 25.7 s), quote-first 19 ($0.040, 9.7 s, 21.1 s) and the agent 25 ($0.165, 42.7 s, 106.8 s). Of 3 questions that should be declined, 2, 3 and 3 were declined. "Correct" means the run succeeded, an expected paper was cited and gate G6 passed; it does not show that every claim or number is supported, that the best passage was cited, or that the answer is complete. Quote-first is evaluation-only and is not in the live app. Details: [fresh-questions-v1](fresh-questions-v1.md).

- Supports: on these 10 questions, with this code, the quote-first variant blocked nothing, answered
  all seven answerable questions with an expected paper and declined all three, at a lower average
  cost than the standard baseline (which fits its needing the retry less often, 3 runs against 7,
  though one run each cannot confirm that).
- Does not support: that quote-first is better in general, that it should replace the baseline, or
  that it matches the agent on harder questions. The agent was not run on the seven answerable
  questions today, so there is no same-day agent comparison on them.
- Not changed: the standard baseline, the agent, the API, the UI and the cloud deployment. Nothing
  here was deployed.
