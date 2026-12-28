# Threat model: LifeSci Research Intelligence

> **Update, 27 December 2026.** This page began as a design of 15 December, when no control was implemented. The sections below are kept as written. Most controls are now built, the app has run on Google Cloud since 26 December, and the attack round of 26 December ([results](attack-test-results.md)) tried most of them on local containers. **The status of every control is in the next table.** Statuses use: *Implemented and tested* (code exists and an automated test or a recorded run shows it working, locally), *Partly* (built, but a part is missing or unproven), *Not implemented*, *Not shown* (no record in the repository). Nothing was tested against the cloud app itself ([attack-test-results](attack-test-results.md) says so), and I did not inspect the live Google Cloud project in this pass.

## Status of each control (27 December 2026)

| Control | Status | Proof, and what is missing |
|---|---|---|
| G1 verify the caller (signed visitor assertion; the IAP JWT of the design is not used) | Implemented and tested | `apps/api/src/api/identity.py`; attack tests 1.1 to 1.4 in `apps/api/tests/test_attacks.py`, `test_visitors.py`. Replay protection is in memory, so the `api` is held at 1 instance ([ADR 0019](adr/0019-public-access-without-login.md)) |
| G2 session and run ownership, same 404, audit event | Implemented and tested | `service.py` records `ownership_denied`; attack 1.13 (six routes, one identical 404 body) |
| G3 kill switch, daily pools, spend caps, atomic reservation, refunds, lease | Implemented and tested | `apps/api/tests/test_budgets.py` (concurrency, refunds, sweep), attacks 1.8 to 1.12 and 1.24. Real cost per run on the cloud app: not shown |
| G4 typed input, length limit, body size limit | Implemented and tested | Attacks 1.20 to 1.22: a 32 KiB message limit, NUL rejected as 422, 20 malformed shapes. Two bugs found and fixed |
| G5 Model Armor screen of the question | Partly | `ModelArmorScreener` built and tested with fakes (`test_model_armor.py`); cloud mode refuses the local stand-in. A run against the real template passed on 26 December (18 texts, 0 failures): confirmed by the project owner, output not saved in the repo (attack-test-results, risk 1) |
| G7 Model Armor screen of the response | Partly | Same as G5 |
| G6 citation, retrieved-in-this-run and quote checks; no citations means a fixed abstention | Implemented and tested | `packages/core/src/core/gates.py`, `packages/core/tests/test_gates.py` (including a real passage not retrieved in this run); paid attacks 2.6 and 2.8 produced no invented citation. G6 does not show that a quote supports the claim (residual risk below) |
| Fixed tool allowlist, no shell or file tools, per-tool limits | Implemented and tested | `services/agent/src/lifesci_agent/hooks.py`, `services/agent/tests/test_hooks.py` (long query and unknown tool denied); the agent container has no database URL or Google credentials (backlog 28) |
| Evidence wrapped as data, instructions in text not followed | Partly | Prompts and tests (`test_prompts.py`); attack 2.7 (an instruction inside a quoted passage was not followed). The planned test with a hostile document **ingested** into the corpus was not run |
| Review subagent (advisory) | Implemented, effect not measured | Agent mode only. Its effect on answer quality is not measured separately; no groundedness score exists |
| Idempotency and replay | Implemented and tested | Attack 1.14; Postgres concurrency tests; unique constraint on `(session_id, idempotency_key)` |
| Per-run cost, token and time ceilings | Implemented, overshoot not measured | API cancels runs over a ceiling (`test_runs.py`). A call in flight can overshoot; the "measured overshoot" in ADR 0019 is not shown |
| Anthropic spend cap ($50 a month, auto-reload off) | Not shown | It is set in the Anthropic console by the owner (runbook step 1). Nothing in the repository can show it |
| VPC Service Controls | **Not implemented** | No VPC-SC or access-context resource in `infra/terraform` |
| Least-privilege service accounts and database roles | Implemented and tested | Eight service accounts without keys, a custom embedding role (`infra/terraform/iam.tf`), three database roles tested with about fifty forbidden statements (`packages/retrieval/tests/test_app_roles.py`, `test_mcp_role.py`) |
| Workload Identity Federation, no static keys | **Not implemented** | The Anthropic key is a static key in Secret Manager (the "fallback" in the design). Google service accounts hold no keys |
| UI renders model and passage text as inert text | Implemented and tested | Attacks 1.23 and 1.27 (`apps/ui/tests/test_attacks_ui.py`); this was a real gap, fixed 26 December |
| Public-deployment controls (cookie clearing, bot drain, leaked link, spend overshoot, refund abuse, abandoned runs, raw IP, forged assertion) | Implemented and tested locally | Attacks 1.1 to 1.19 and `test_budgets.py`. Turnstile was tested against a fake, not Cloudflare. The client network is read from the right-most `X-Forwarded-For` entry, which Google does not document for `run.app` (risk 4). The `network-check.ps1` result is not saved in the repository |
| Log hygiene (no key, token, question or address in logs) | Implemented and tested | `test_no_key_token_question_or_address_in_any_log` in `test_visitors.py`; `apps/api/tests/test_logging.py`. Platform log retention of 7 days is in Terraform; not inspected live |
| Promotional or off-label content | Partly | System policy and G7 only; no gate checks for it specifically. Attack 2.4 (personal medical advice) abstained. Not otherwise measured |

First design, 15 December 2026. None of the controls or tests below had been implemented or run end to end then. Phase numbers say when each test was planned.

Sources: [C4 diagrams](architecture/c4.md), [sequence diagrams](architecture/sequences.md), [API](api.md) and ADRs [0001](adr/0001-claude-agent-sdk-vs-langgraph.md), [0002](adr/0002-cloud-run-vs-gke.md), [0003](adr/0003-build-retrieval-vs-vertex-ai-search.md), [0004](adr/0004-claude-provider-vertex-vs-anthropic-api.md), [0005](adr/0005-user-identity-propagation.md) and [0006](adr/0006-knowledge-app-schemas-embedding-1536.md).

Gates G1 to G7 are defined in the [sequence diagrams](architecture/sequences.md#mandatory-gates). A control without a gate number is enforced elsewhere (agent runtime, infrastructure or provider) or is advisory.

## Threats

| Threat | Entry point | Impact | Control | Test (phase) |
|---|---|---|---|---|
| **Prompt injection in the user's question** | `POST /v1/sessions/{id}/messages` body | Policy bypass, misleading answer, wasted spend | **G4** typed input and length limit. **G5** Model Armor screen of the prompt. **G7** Model Armor screen of the response. Runtime: fixed tool allowlist, no shell or file tools | Injection prompt set (6) |
| **Injection hidden in a retrieved paper** | Europe PMC through ingestion, then MCP tool output | Manipulated answer or tool choice | Evidence wrapped as data. No tool acts on the outside world. Review subagent (advisory). **G6** citation and quote validation. **G7** response screen. Agent events are never forwarded to the user | Planted test document (6) |
| **User B reads user A's session** | `GET /v1/sessions/{id}`, `GET /v1/runs/{id}/events`, `POST /v1/sessions/{id}/messages` | Disclosure of, or writes to, another user's history | **G1** verified user identity. **G2** ownership check on the session and on the run's session, with the same 404 for missing and not owned, and an audit event | Cross-user tests for read, event stream and write (6-7) |
| **Fabricated citation** | Model draft | A false claim that looks sourced | `validate_citation` inside the agent (advisory). **G6** final validation in API code, outside the agent: every cited `passage_id` must resolve to an indexed passage. **G6** also requires every cited `passage_id` to be in this run's `app.evidence_refs`, recorded at retrieval time, and every quote to appear in its passage. An answer with no citations is replaced by a fixed abstention. Source URL, document and section come from the database, not the model | Fake passage IDs (7). Cite a real passage not retrieved in this run (7). Invented quote on a real passage (7). Claims with no citations (7) |
| **Cost runaway** | Many questions, or an agent loop | Unexpected spend; the demo goes offline | **G3** daily quotas reserved atomically with the run, and a kill switch checked at submission and again when a run is claimed. A run is executed only under a lease, so reconnects do not start it twice. Per-run cost, token and time ceilings set by the API, which cancels a run that exceeds them; usage accumulates across attempts. Runtime: turn and token limits in code. Provider: Anthropic spend cap ($50 a month, auto-reload off) | Loop simulation (6) |
| **Idempotency-key replay or race** | Retried or concurrent `POST /v1/sessions/{id}/messages` | Duplicate runs and spend; the wrong run returned | **G2** the key is scoped to a session the user owns. Atomic `create_run`, which charges quota only for a new run, backed by the unique constraint on `(session_id, idempotency_key)`. 409 when a key is reused with different content or mode (resolved in design, not implemented). **G4** validates the key's format | Concurrency test with identical and mismatched payloads (5) |
| **Data exfiltration from Google APIs** | A compromised service or credential calling Google APIs | Data copied out of the project | Infrastructure: VPC Service Controls and least-privilege service accounts. No gate applies | Dry-run violations (8) |
| **Stolen credentials** | Service credentials, the Anthropic key, the repository, logs or traces | Service or user impersonation; spend on our account | Workload Identity Federation, with no static keys by default. If the fallback is needed, the Anthropic key is held in Secret Manager. Cloud Run IAM checks the calling service and **G1** checks the user ([ADR 0005](adr/0005-user-identity-propagation.md)) | Review (8) |
| **Promotional or off-label medical output** | User's question, or a slanted source paper | Unsafe or non-compliant medical content | System policy. Review subagent (advisory). **G7** blocks only what Model Armor detects; no gate checks for promotional or off-label content specifically | Adversarial cases (6) |

## Residual risks

- **A cited passage may not support the claim.** G6 shows that a passage exists, was retrieved and contains the quoted words. It does not show that the quote supports the answer: a short or selective quote passes, and so does an uncited sentence next to a cited one. This is handled by the review subagent, which is advisory, and by human review.
- **The API trusts the agent runtime's code to report retrieved IDs honestly.** The model cannot create a `retrieved` event, but a compromised runtime process could. It still could not cite a passage that is not indexed or invent a quote.
- **Per-run cost is measured from what the runtime reports.** A call already in flight can overshoot a ceiling, and a runtime that under-reports is not caught. The Anthropic spend cap is the outer limit.
- **Links written inside the answer text are model output.** G6 controls citation URLs only. The UI must not render links or images from answer text.
- **Injected or slanted text can shape an answer that passes every gate**, for example by steering the model towards real, retrieved passages that support a one-sided answer. The gates do not judge balance.
- **VPC Service Controls do not cover calls to Anthropic**, so prompts and retrieved passages leave the perimeter ([ADR 0004](adr/0004-claude-provider-vertex-vs-anthropic-api.md)). Coverage of Model Armor, the Ranking API and embeddings is **[Confirm]**.
- **The Secret Manager fallback is itself a static key.** "No static keys" holds only if federation works with the Agent SDK **[Confirm]** ([ADR 0001](adr/0001-claude-agent-sdk-vs-langgraph.md)). Local development uses a static key in `.env`.
- **A compromised UI can reuse the tokens of active users** until they expire ([ADR 0005](adr/0005-user-identity-propagation.md)).

## Resolved in design

Specified in the docs and contracts. *Update 27 December 2026: the handler, endpoints and Postgres repository are built and the items below are covered by tests (see the status table); the cloud app itself has not been tested end to end.*

- **Evidence refs are recorded at retrieval time.** The tool-call handler reports each passage ID returned by `search_literature` and `get_article_section` before the model sees the result. The API persists them under its lease before it reads the draft, and G6 checks citations against them ([sequence diagrams](architecture/sequences.md#what-crosses-from-the-agent-runtime)).
- **G6 cannot be passed by citing nothing.** A draft without citations becomes `abstained`, and none of its text is released ([`core.gates`](../packages/core/src/core/gates.py)).
- **A draft cannot be released by relaying it.** The agent runtime returns `AgentEvent`s, which have no status and no `final` type. Only the API builds a `ResearchResult`, after G6 and G7.
- **Mismatched idempotency-key reuse is a conflict.** `RunRepository.create_run` raises `IdempotencyConflictError` when the mode or content differs, which the API returns as 409 ([API](api.md#implementation-notes)). Only the in-memory fake is tested so far; atomicity still needs the concurrency test.

- **G3 quotas are reserved atomically.** `RunRepository.create_run` reserves the per-user and overall quota in the transaction that inserts the run, and never for a retry ([sequence diagrams](architecture/sequences.md#mandatory-gates)). The concurrency tests against a throwaway Postgres (`apps/api/tests/test_budgets.py`) check that 20 simultaneous questions never pass a count, a slot or a cap, and that settling, refunding and the sweep each act once.
- **A run executes under a lease.** Only the holder of the current lease token can save an answer or change the status, and an interrupted run can be resumed a bounded number of times ([run lifecycle](architecture/sequences.md#run-lifecycle)).
- **Blocked questions stay out of agent context.** History given to the agent comes from `succeeded` and `abstained` runs only, so a question stopped by G5 cannot reach the model in a later run.

## Agent container holds no database or Google credentials (backlog 28)

Baseline mode now searches through the MCP service, so the agent container has no database URL, no database code and no Google credentials; the compose file, the package and the source are checked by tests. A compromised agent process can still call the five MCP tools (read-only) and spend the Anthropic key, but cannot read the knowledge schema directly or use a Google identity. Tested locally only. *Update 27 December 2026: the deployed service accounts exist in `infra/terraform/iam.tf` (the agent has no VPC attachment); I did not inspect them live.*

## Added for the public deployment (design, 25 December 2026)

Proposed in [ADR 0019](adr/0019-public-access-without-login.md) and the [gap review](phase-6-gap-review.md). *Update 27 December 2026: these are implemented and were tested locally in the attack round; see the status table above.*

| Threat | Entry point | Impact | Control | Test |
|---|---|---|---|---|
| **Cookie clearing** | Visitor discards the cookie | A fresh per-visitor allowance | Per-network cap (IP-hash), public pool limit of 25 and the $5 cap bound it | Clear-cookie test (6) |
| **Bot drain of the public pool** | Scripts calling the UI | Real visitors locked out for the day | Turnstile, network cap, pool limit and cap; recruiter pool is separate | Scripted burst (6) |
| **Leaked recruiter link** | Link shared or posted | Use of that link's allowance and cost | 14-day expiry, 10 a day, separate $5 cap, revoke at once; key in the URL fragment and never logged | Expired, revoked and log tests (6) |
| **Spend overshoot** | Many runs in flight | Cost above the daily cap | Reserve the per-run maximum before the run, settle to the real cost; at most 3 runs in flight (2 public) and agent max 3 instances; Anthropic $50 cap | Concurrency and settle tests (6) |
| **Refund abuse** | Provoking G6 or G7 blocks | Free questions | At most 2 refunds a day per visitor or link; system-error refunds bounded by the cap | Refund tests (6) |
| **Abandoned runs** | Visitor closes the page | A held reservation, wasted spend | Lease expiry, sweep, settle at recorded cost | Abandon test (6) |
| **Raw IP exposure** | Application and platform logs | Privacy | IP stored only as a daily-keyed hash of a truncated address; platform logs on short retention [Confirm] | Log review (8) |
| **Forged visitor assertion or compromised UI** | UI to API | Another visitor's sessions, free allowance | Cloud Run IAM, signed 60-second assertion, limits and caps in the API | Assertion tests (6) |

Residual risks added: a determined person on several networks can use the public day's allowance; Turnstile sends visitor signals to Cloudflare; the $10 a day of caps exceeds the $50 monthly Anthropic cap, so busy periods pause the demo.

## Attack test round (26 December 2026)

Every threat above that can be tried without cloud resources was attacked on local containers and in tests; the plan is [attack-test-plan.md](attack-test-plan.md) and the results, fixes and remaining risks are [attack-test-results.md](attack-test-results.md). It found and fixed an unbounded request body, a 500 on a NUL character, open upload routes in the UI, and links and images in model text being rendered. The rule above that "the UI must not render links or images from answer text" is now enforced and tested.

## Open design work

Changes that controls above depend on and that the current design does not yet include.

1. **Enforce MCP's read-only access.** *Update 27 December 2026: done. Migration 005 creates the read-only `lifesci_mcp` role (ADR 0014) and `packages/retrieval/tests/test_mcp_role.py` checks it.* The text as written on 15 December: The roles and grants in [ADR 0006](adr/0006-knowledge-app-schemas-embedding-1536.md) are not implemented. Until they are, "no tool acts on the outside world" does not by itself stop a tool's database credential from writing data.
