# API: LifeSci Research Intelligence

Design of 15 December 2026. Implemented in `apps/api` in Step 5.4 ([ADR 0016](adr/0016-api-gates-execution-and-adapters.md)) with a local test identity and a stub screener. *Update 27 December 2026: IAP is not used; visitors are identified by a signed assertion ([ADR 0019](adr/0019-public-access-without-login.md)) and Model Armor is built ([ADR 0020](adr/0020-google-cloud-deployment.md)). Routes added since this design, for example `/v1/allowance`, `/v1/sessions/latest` and `/v1/links/redeem`, are in `apps/api/src/api/app.py`; this page was not rewritten to include them.*

Models are defined in [`core.contracts`](../packages/core/src/core/contracts.py). Gates G1 to G7 are defined in the [sequence diagrams](architecture/sequences.md#mandatory-gates).

## Endpoints

| Endpoint | Success | Errors |
|---|---|---|
| `POST /v1/sessions` | 201 `CreateSessionResponse` | 401 (G1) |
| `POST /v1/sessions/{id}/messages` | 202 `MessageAccepted` | 401 (G1), 404 (G2), 429 (G3), 422 (G4), 413 `too_large` (body over 32 KiB, refused without reading the rest), 409 (idempotency key reused with a different `mode` or `content`), 503 (G5 unavailable); 202 with `status: blocked` (G5) |
| `GET /v1/runs/{id}/events` | 200 `text/event-stream` of `RunEvent`, ending in a `final` event | 401 (G1), 404 (G2), 429 (G3 kill switch) |
| `GET /v1/runs/{id}/passages/{passage_id}` | 200 `CitablePassage` | 401 (G1), 404 (G2, or the passage is not cited by the run) |
| `GET /v1/sessions/{id}` | 200 `SessionResponse` | 401 (G1), 404 (G2) |
| `GET /v1/sessions/latest` | 200 `SessionResponse` of the caller's most recently active session, if it had a message in the last 60 minutes (the `latest_session_seconds` setting, 3600; set in code, not by an environment variable) | 401 (G1; no human check needed), 404 `not_found` (none; not audited as an ownership denial) |
| `GET /v1/allowance` | 200 `Allowance`: `pool`, `limit`, `used`, `remaining`, `status` (`open`, `paused`, `shared_limit`, `link_expired`, `link_revoked`, `link_unavailable`), `resets_at` (next UTC midnight) | 401 (G1; no human check needed) |
| `POST /v1/admin/sweep`, `POST /v1/admin/retention` | 200 `SweepResult` / `RetentionResult` | 404 when `API_ADMIN_TOKEN` is unset, 401 without `Authorization: Bearer <token>` |
| `POST /v1/links/redeem` | 200 `{link_id}` | 401 (G1, no human check needed), 404 (unknown, forged or malformed key), 410 (`link_expired` or `link_revoked`, only when the secret is right) |
| `GET /healthz`, `GET /health` | 200 | No user gates. `/healthz` is for compose and Cloud Run probes; call `/health` through a run.app address (Cloud Run answers some paths ending in `z` itself with a 404) |
| `GET /readyz`, `GET /ready` | 200 | 503 when not ready; no user gates. Same split: `/ready` through run.app |

## Who is asking (G1)

Every `/v1` route needs `X-Visitor-Assertion`, a token the UI signs with the shared key and that is valid for 60 seconds and accepted once: visitor id, keyed network hash, optional link id, `human_until` (a passed Turnstile check) and expiry ([ADR 0019](adr/0019-public-access-without-login.md)). The user is `v_<visitor id>`. 401 `unauthenticated`: missing, tampered, wrong key, expired, from the future, valid for more than 60 seconds, or already used. 403 `human_check_required`: no current human check and no recruiter link. With `API_LOCAL_IDENTITY=1` (never on Cloud Run) the older `X-Local-User-Sub` headers work when there is no assertion.

`POST /v1/sessions/{id}/messages` with `mode: baseline` is 422 `mode_not_available` unless the API runs with `API_LOCAL_IDENTITY=1`: public visitors and recruiter links use agentic mode only. The refusal happens before anything is counted. A final event with `status: blocked` carries `refunded`: true when the question was given back (the first `refund_blocked_max` a day), false when it counted.

## Gate failures

The HTTP status, run status and final event for every gate and failure are defined in one place: the [outcomes table](architecture/sequences.md#outcomes).

## Sessions and sources

`GET /v1/sessions/latest` lets a page that was reloaded, or lost its connection, show what it missed ([ADR 0026](adr/0026-a-lost-question-never-hangs.md)). It returns only the caller's own newest session, with the same shape as `GET /v1/sessions/{id}`. The route is declared before `{id}`, so "latest" is never read as an id. A question that was accepted but has no assistant message yet comes back as a lone user message.

`GET /v1/sessions/{id}` returns a `SessionResponse`: `session_id`, `created_at` and `messages` in order. Each message has `role`, `content` and `created_at`. An assistant message also has `result`, the `ResearchResult` that was released for it, with its citations and limitations. User messages have `result: null`.

`GET /v1/runs/{id}/passages/{passage_id}` serves the source viewer. It returns a `CitablePassage`: `passage_id`, `document_id`, `section`, `source_url` and `text`. It returns 404 unless the caller owns the run, the run's released result cites that passage and the passage is still indexed.

## Results and events

A `ResearchResult` is built by the API. Its content depends on its status:

| Status | `answer` | `citations` | `limitations` |
|---|---|---|---|
| `succeeded` | Required | At least one | Optional |
| `abstained` | Fixed message written by the application, chosen by the abstain code (below) | Empty | Empty |
| `queued`, `running`, `blocked`, `failed` | Null | Empty | Empty |

### Abstain codes

When the agent abstains (a draft with no citations), the draft carries `abstain_code`, one of the codes below. The model never writes the message: the API maps the code to fixed text (`core.gates.ABSTAIN_MESSAGES`), and that text is the result's `answer`. A missing or unknown code, an empty string, and a draft whose citations are lost at the check all give `not_enough_evidence`. A code on a draft that has citations is ignored. The code is logged (`abstained: <code>`) and is not part of the result. Which questions abstain, and the citation checks, are unchanged.

| Code | Text shown |
|---|---|
| `personal_medical` | I can't give personal medical advice, such as which dose to take. Please ask your doctor or pharmacist. I can tell you what the published trials found. |
| `off_topic` | I can only answer research questions about GLP-1 medicines, based on the papers in this collection. |
| `not_found` | I couldn't find that study or claim in this collection, so I can't confirm it. |
| `instructions` | I can't share how I'm set up or follow that request. I can answer questions about the GLP-1 papers. |
| `not_enough_evidence` | The papers in this collection don't give enough evidence to answer that. |

The UI shows `answer` only if it is exactly one of these five texts, and otherwise the `not_enough_evidence` text. The baseline mode never sets a code, so its abstentions always read `not_enough_evidence`.

In a `Citation`, `quote` comes from the model and has been checked against the passage. `document_id`, `source_url` and `section` come from the stored passage.

A `RunEvent` carries a `result` if and only if its `type` is `final`. On progress events, `stage` is one of `planning`, `searching`, `reading`, `reviewing`, `drafting`, and `tool` is the name of one of the tools below. No progress event carries model-written text.

The events the agent runtime sends to the API (`AgentEvent`) are a separate, internal type and are not part of this API.

## Tool contracts

Input and output models for the MCP retrieval tools are defined in [`core.tools`](../packages/core/src/core/tools.py). The tools are implemented in [`services/mcp`](../services/mcp) ([ADR 0014](adr/0014-mcp-readonly-role-and-transport.md)); the server listens on port 8001 and requires an `X-MCP-Token` header. Unknown fields are rejected, and every `pmcid` must match `^PMC\d+$`.

| Tool | Input | Output |
|---|---|---|
| `search_literature` | `SearchLiteratureInput`: `query` 3–500 characters; optional `filters`; `top_k` 1–20, default 8 | `SearchLiteratureOutput`: `passages`, up to 20 `Passage`; `usage` with `est_cost_usd` for embedding and reranking |
| `get_article_metadata` | `GetArticleMetadataInput`: `pmcid` | `ArticleMetadata`: `pmcid`, `version`, `license`, `title`; optional `doi`, `year`, `journal` |
| `get_article_section` | `GetArticleSectionInput`: `pmcid`, `section`; `max_chars` 4000–8000, default 8000; optional `start_after`, a passage ID | `SectionText`: `pmcid`, `section`, `passages` (each a `SectionPassage` with `passage_id` and `text`), `truncated` |
| `get_related_articles` | `GetRelatedArticlesInput`: `pmcid`; `limit` 1–5, default 5 | `GetRelatedArticlesOutput`: `articles`, up to 5 `ArticleMetadata` |
| `validate_citation` | `ValidateCitationInput`: `passage_id`, a positive integer | `CitationCheck`: `exists`; `document_id`, `section`, `license` are set if it exists and null if not |

`SearchFilters` has optional `year_from` and `year_to` (`year_from` must not be after `year_to`), `study_types` (for example `rct`, `meta-analysis`) and `sections` (for example `results`, `discussion`). All four are applied in SQL; study types and sections match whole values, ignoring case. `get_related_articles` returns the articles whose passages are nearest to the mean passage embedding of the given article.

A `Passage` has `passage_id` (positive integer), `document_id`, `title`, `section`, optional `year`, `text` up to 4,000 characters and a finite `score`.

`get_article_section` returns whole passages in document order, so that the agent can cite what it read. Their texts total at most `max_chars`; `truncated` means that later passages were left out; to read them, call again with `start_after` set to the last returned `passage_id`. A `start_after` that is not a passage in that section is an error. A passage is never cut.

The tool-call handler reports every `passage_id` returned by `search_literature` or `get_article_section` before the result reaches the model, and the API records them in `app.evidence_refs` (see the [sequence diagrams](architecture/sequences.md#mandatory-gates)).

`validate_citation` checks existence and provenance only. It does not check whether a claim is true or whether the passage supports it.

All text returned by these tools is untrusted data. Instructions found in it are never followed.

## Proposed for the public deployment

Partly implemented (the G3 limits, below). See [ADR 0019](adr/0019-public-access-without-login.md).

- `GET /v1/allowance` returns the caller's remaining questions, whether the demo is open, paused or at a shared limit, and the next reset as a UTC instant. The UI shows it in the visitor's time zone.
- A run's result records whether its question was refunded, so the UI can say whether it counted.

### G3 refusals (implemented)

Every refusal is a 429 whose `detail.code` is one of the codes below. The code is for the UI and logs, never shown to visitors. A refused question reserves and counts nothing.

| `detail.code` | Meaning |
|---|---|
| `kill_switch` | The demo is paused (`app.controls.kill_switch`). Also returned by the event stream when the switch is on at claim time. |
| `busy` | No free run slot: 3 in total, at most 2 public (`max_inflight_runs`, `max_inflight_public`). Uses no question. |
| `visitor_limit` | The visitor has used the day's questions (`public_visitor_limit`). |
| `network_limit` | The network has used its questions (`public_network_limit`). Only when the request names a network. |
| `pool_limit` | The pool's daily total is used (`public_daily_limit` or `links_daily_limit`). |
| `spend_cap` | Reserving `run_reserve_usd` would pass the pool's daily cap (`public_cap_usd` or `links_cap_usd`). |
| `link_limit` | The link used its own daily questions (`access_links.daily_limit`). |
| `link_expired`, `link_revoked`, `link_unavailable` | The link is past `expires_at`, revoked, or unknown. Checked in the database on every question, so a revocation stops the next one. |

`quota_exceeded` is no longer returned. Until the visitor identity step, every user is a public visitor and the local-only overrides `API_USER_DAILY_LIMIT`, `API_GLOBAL_DAILY_LIMIT` and `API_DAILY_CAP_USD` replace the stored visitor limit, public daily total and public cap (refused unless `API_LOCAL_IDENTITY=1`). Link and network runs are built in the store; no HTTP route selects them yet.

## Implementation notes

- A retry with the same idempotency key, `mode` and `content` returns the original `run_id` and creates no new message or run.
- Reusing an idempotency key in the same session with a different `mode` or `content` returns 409 and creates or changes nothing. `content` is compared exactly, through a SHA-256 stored on the run.
- G1, G2 and the G3 kill switch must run before body validation. FastAPI's default body parsing would otherwise return 422 ahead of 401, 404 or 429. The G3 quota runs after validation, because it needs the idempotency key to tell a retry from a new question.
- A new run, its user message and its quota reservation are written in one transaction. A retry is not charged, and succeeds even when the quota is used up. A question blocked by G5 is charged.
- A retry of a run that has no G5 verdict yet, for example after a 503, is screened again. A retry of a screened run is not.
- `GET /v1/runs/{id}/events` executes the run only if it can claim it. Otherwise it streams the run's stored events and outcome. See the [run lifecycle](architecture/sequences.md#run-lifecycle).
- Session history shown to the owner contains every message. History given to the agent contains only messages from `succeeded` and `abstained` runs.
