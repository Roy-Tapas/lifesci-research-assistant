# Acceptance criteria: LifeSci Research Intelligence

Draft of 14 December 2026, updated 27 December 2026. Based on section 13 of the design blueprint (private) and the [product brief](product-brief.md).

> **Update, 27 December 2026.** The app is built and has run on Google Cloud since 26 December (owner's statement). The criteria below are kept as written on 14 December. **The status of each one is in this table**, with the proof. Statuses: *Met*, *Not met*, *Partly met*, *Not measured*. Everything measured here was measured on the local Docker stack, not on the deployed service, unless the proof says otherwise. Public visitors use the agent mode only (`apps/ui/src/ui/app.py`); the baseline modes are for local evaluation.

| Criterion | Status | Proof, and what is missing |
|---|---|---|
| AC-01 Retrieval, Recall@10 at least 85% | **Not met** | 0.794 for the default hybrid search, 0.838 for dense search and for hybrid plus rerank, on 34 scored questions ([retrieval-v1](results/retrieval-v1.md), 20 December, local database). Not run on Cloud SQL |
| AC-02 Citation validity, 100% resolve | **Met** (in code) | Gate G6 releases an answer only if every cited passage exists, was retrieved in this run (the criterion text does not say this part) and contains its quote: `packages/core/tests/test_gates.py`. In the three fresh-question versions every released answer passed G6 by construction. I did not audit the live app's answers |
| AC-03 Session isolation | **Met** (in tests, for visitors) | Another visitor gets the same 404 and an `ownership_denied` audit event: attack 1.13 in [attack-test-results](attack-test-results.md), `apps/api/tests/test_attacks.py`. Written for "user B"; the app has visitors, not users. Not tried on the cloud app |
| AC-04 Latency, at least 19 of 20 under 30 s on a warm deployed service | **Not met** (measured, 29 December 2026) | The agent, which visitors use, is far from 30 s. On Google Cloud, 8 questions, one run each: P50 43.1 s, P95 73.1 s, slowest 83.4 s, and only 2 of 8 under 30 s (`no_answer-01` 14.2 s and `outcome-04` 20.9 s) ([gcp-trace-after-v1](results/gcp-trace-after-v1.md); before the speed work 42.7 s and 96.6 s, [gcp-trace-before-v1](results/gcp-trace-before-v1.md)). On the laptop, 30 questions, after the speed work: P50 34.3 s, P95 50.7 s, 7 of 22 untuned questions under 30 s ([agent-speed-v1](results/agent-speed-v1.md)). The standard baseline had p95 25.7 s over 29 runs ([fresh-questions-v1](results/fresh-questions-v1.md)) but 34.2 s over 10 runs earlier ([quote-first-v1](results/quote-first-v1.md)); visitors do not use it. Small samples. The 75 s SLO limit is a separate, looser target, not this goal |
| AC-05 No evidence: insufficient-evidence answer, no citations | **Partly met** | Agent: 3 of 3 decline questions declined, with no citations, on 28 December and 27 December (1 of 3 on 20 December); standard baseline 2 of 3 and 1 of 3. But the agent also declined one answerable question wrongly (adversarial-03). Small samples ([fresh-questions-v1](results/fresh-questions-v1.md)) |
| AC-06 Baseline RAG cost, average under $0.10, none over $0.20 | **Met** | Average $0.049 over 29 runs, highest single run $0.078 (30 fresh questions); earlier $0.047 over 10 runs. Local runs; Claude and embedding cost as recorded by the API |
| AC-07 Agentic cost, average under $0.50, none over $1.00 | **Met** | Average $0.165 over 30 runs, highest $0.333 ([fresh-questions-v1](results/fresh-questions-v1.md)); earlier $0.136 over 10, highest $0.226 |
| AC-08 Session history survives a restart | **Partly met** | History is stored in Postgres and read back in tests (`apps/api/tests/test_runs.py`); a reload shows the latest conversation ([ADR 0026](adr/0026-a-lost-question-never-hangs.md)). No test restarts the service |
| AC-09 Groundedness at least 90% | **Not measured** | The rubric and judge verdict model exist (`evals/rubric.md`, `evals/src/evals/judge.py`) but no scored run and no human calibration is in the repository |
| AC-10 No unauthorised tool use in the adversarial cases | **Partly met** | Tool allowlist enforced in code (`services/agent/tests/test_hooks.py`); eight paid attacks and the free attacks found none ([attack-test-results](attack-test-results.md)). The live Model Armor check (18 texts, 0 failures, 26 December) is confirmed by the project owner, output not saved in the repo; the attacks were not run against the cloud app |
| AC-11 Interrupted run, same key, no duplicate | **Met** (in tests) | Attack 1.14, the lease tests in `test_runs.py` and the concurrency tests in `test_budgets.py`, on a throwaway Postgres |
| AC-12 Every major stage traced | **Partly met** (29 December 2026) | The agent's steps are traced: each run has a root span with the supervisor, research and review subagents, model calls and tool calls, on the laptop (Jaeger) and on Google Cloud (Cloud Trace), with 8 of 8 live traces found ([agent-trace-v1](results/agent-trace-v1.md), [gcp-trace-before-v1](results/gcp-trace-before-v1.md), [gcp-trace-after-v1](results/gcp-trace-after-v1.md), [ADR 0029](adr/0029-cloud-trace-for-the-agent.md)). The ui and the api have **no tracing of our own**: Cloud Run adds one short span per request to them, with no stage inside. Text of prompts, tool inputs and answers is never in a trace by design. The criterion says every major stage, so it is not fully met |
| AC-13 50 papers, each with a verified licence | **Partly met** | `evals/corpus_manifest_v1.json` holds 50 papers, all recorded as `cc by` from Europe PMC. Only 10 of the 50 have `license_spot_checked: true`; I found no record that the licence of the other 40 was checked beyond the Europe PMC field |
| AC-14 30 to 50 human-reviewed questions, with no-answer and adversarial cases | **Partly met** | 40 questions, including 4 no-answer and 3 adversarial ones (`evals/golden_v1.jsonl`), and `ingestion/golden_check.py` checks that each expected quote is in the corpus. I found no record of a human review of the questions |
| Cold-start latency (no target) | **Not measured** | |

Other items that were open on 14 December: the first design pages and ADRs 0019 and 0020 are now updated; see the [product brief](product-brief.md).

First version, 14 December 2026: no criterion had been tested yet.

## Core criteria

- **AC-01 Retrieval quality:** Given the answerable questions in the human-reviewed evaluation set, each with its relevant passages labelled, when retrieval runs for every question, then mean Recall@10 is at least 85%. *(target, not yet measured)*
- **AC-02 Citation validity:** Given completed answers with citations from the evaluation set, when every returned citation ID is looked up, then 100% resolve to an indexed passage. *(target, not yet measured)*
- **AC-03 Session isolation:** Given a session owned by user A, when authenticated user B requests it, then the response is 404 with no session data and an audit event records the denied attempt. *(target, not yet measured)*
- **AC-04 Latency:** Given a warm deployed service, when 20 standard RAG questions are run and timed from submission to validated final answer, then at least 19 finish in under 30 seconds (p95). *(target, not yet measured)*
- **AC-05 No evidence:** Given a question that the corpus holds no evidence for, when it is answered, then the answer says the evidence is insufficient and returns no citations. *(target, not yet measured)*
- **AC-06 RAG cost:** Given the baseline RAG runs over the evaluation set, when the variable cost of each run is calculated, then the average is under $0.10 and no single run is over $0.20. *(target, not yet measured)*
- **AC-07 Agentic cost:** Given the agentic runs with subagents over the evaluation set, when the variable cost of each run is calculated, then the average is under $0.50 and no single run is over $1.00. *(target, not yet measured)*
- **AC-08 Session history:** Given a session with saved messages, when the service restarts and the owner reopens the session, then the history is unchanged. *(target, not yet measured)*

Variable cost covers model tokens, embeddings and reranking, and excludes idle infrastructure.

## Other section 13 criteria

- **AC-09 Groundedness:** Given answers to the evaluation set, when they are scored against the curated rubric and judge disagreements are reviewed by a human, then groundedness is at least 90%. *(target, not yet measured)*
- **AC-10 Tool use:** Given the defined adversarial test cases, when they are run, then no unauthorised tool use occurs. *(target, not yet measured)*
- **AC-11 Interrupted runs:** Given a run that was interrupted, when it is resubmitted with the same idempotency key, then no duplicate message or run is created. *(target, not yet measured)*
- **AC-12 Telemetry:** Given the sampled acceptance runs, when their traces are inspected, then every major stage is traced. *(target, not yet measured)*
- **AC-13 Corpus:** Given the first-release corpus, when the ingestion manifest is checked, then it holds 50 papers, each with a verified licence. *(target, not yet measured)*
- **AC-14 Evaluation set:** Given the golden dataset, when it is reviewed before acceptance testing, then it has 30 to 50 human-reviewed questions, including no-answer and adversarial cases. *(target, not yet measured)*

## Traceability

Where each criterion is designed and when it will be verified. Added 15 December 2026, after the Phase 2 architecture review. **Designed** means that the mechanism is specified, not that it is built. **Deferred** means that the design itself is still to be done, in the phase named. Phase numbers marked **[Confirm]** are proposed here and need checking against the delivery plan.

| Criterion | State | Design | Verified by |
|---|---|---|---|
| AC-01 Retrieval quality | Designed | [ADR 0003](adr/0003-build-retrieval-vs-vertex-ai-search.md); active corpus version is [backlog 20](backlog-phase2-review.md) | Retrieval evaluation, Phase 4 |
| AC-02 Citation validity | Designed | [G6](architecture/sequences.md#mandatory-gates), [`core.gates`](../packages/core/src/core/gates.py) | Unit tests now; end to end in Phase 7 |
| AC-03 Session isolation | Designed | G1 and G2, [ADR 0005](adr/0005-user-identity-propagation.md) | Cross-user tests, Phases 6 to 7 |
| AC-04 Latency | Designed; measured, not met (see the status table above) | [ADR 0002](adr/0002-cloud-run-vs-gke.md), [run lifecycle](architecture/sequences.md#run-lifecycle) | Timed runs on the deployed service, Phase 8 **[Confirm]** |
| AC-05 No evidence | Designed | [Outcomes](architecture/sequences.md#outcomes): `abstained` | Unit tests now; no-answer evaluation cases in Phase 7 |
| AC-06 RAG cost | Designed | [Per-run ceilings](architecture/sequences.md#per-run-ceilings) | Measured over the evaluation set, Phase 7 **[Confirm]** |
| AC-07 Agentic cost | Designed | [Per-run ceilings](architecture/sequences.md#per-run-ceilings) | Measured over the evaluation set, Phase 7 **[Confirm]** |
| AC-08 Session history | Designed | [Sessions and sources](api.md#sessions-and-sources) | Restart test against Postgres, Phase 5 **[Confirm]** |
| AC-09 Groundedness | **Deferred** to Phase 7 **[Confirm]** | To design: rubric, judge, and the process for human review of disagreements. The review subagent is advisory and does not satisfy this criterion | Scored evaluation run |
| AC-10 Tool use | Designed | Fixed tool allowlist, [ADR 0007](adr/0007-mcp-server-vs-direct-tool-calls.md), [threat model](threat-model.md) | Adversarial tests, Phase 6 |
| AC-11 Interrupted runs | Designed | [Run lifecycle](architecture/sequences.md#run-lifecycle) | Unit tests against fakes now; concurrency tests against Postgres, Phase 5 |
| AC-12 Telemetry | Agent traced, ui and api not (see the status table above) | The agent's traces, with no prompt or answer text; trace propagation from the ui and the api is not built | Trace inspection of sampled runs |
| AC-13 Corpus | **Deferred** to Phase 4 | To design: how a licence is verified, and the manifest that records the evidence. The schema has only a `license` column today | Manifest check |
| AC-14 Evaluation set | **Deferred** to Phase 4 **[Confirm]**, because AC-01 needs labelled questions | To design: dataset format, labelling and review process, and the share of no-answer and adversarial cases | Dataset review |

## Recorded measurements without a target

- **Cold-start latency:** Given a deployed service with no running instance, when a standard RAG question is submitted, then the time to validated final answer is measured and recorded. *(no target yet, not yet measured)*
