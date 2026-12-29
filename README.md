# LifeSci Research Assistant

> **Research use only. Not medical advice.** See [DISCLAIMER.md](DISCLAIMER.md).

LifeSci answers questions about GLP-1 and metabolic disease research from a small set of open-access trial papers, and shows the exact passage behind each citation.

- **Answers are checked by code, not only by prompts.** If the citation checks fail, the answer is blocked instead of shown.
- **An agent does the research.** One Claude subagent searches the papers, and another reviews the draft.
- **It is measured, in small samples.** On 30 questions, after the speed work, on the author's laptop, the agent answered **27 of 27** answerable questions correctly and declined **3 of 3** that the papers cannot answer. P95 time fell from 106.8 s to **50.7 s**, P50 from 42.7 s to **34.3 s**, and the average cost per run from $0.165 to **$0.153**. A simpler baseline answered 12 of the same 27 (with one retry), and a quote-first baseline 19 ([table below](#how-the-modes-compare-on-the-same-30-questions)).
- **Read those numbers with care.** One run per question. The questions had been seen before, and 8 of them were used for tuning. "Correct" means the run succeeded, an expected paper was cited and gate G6 passed; it does not show that every claim is supported. On the 22 questions that were **not** used for tuning, P95 went from 55.9 s to 43.9 s. **The 30-second goal is not met.** Details: [agent-speed-v1](docs/results/agent-speed-v1.md).

**The app is live on Google Cloud: <https://lifesci-ui-771280243880.us-central1.run.app>.** No login is needed. The same code also runs locally with Docker Compose (see [Quick start](#quick-start)); locally, user identity and the safety screening gates are stand-ins. See [Live on Google Cloud](#live-on-google-cloud).

![The LifeSci Research Assistant web app, run locally: an empty chat, three example questions, the question box with the notice and the 0/2000 counter under it, and the narrow Status panel on the right](docs/images/app-screenshot.png)

*The app running locally (the current screen, with no question asked; no paid call was made for this picture). It was taken on the local stack, not on the live address. An earlier screenshot of an answered question showed the old screen and the old name and was removed.*

## Live on Google Cloud

The deployment is described by code in this repository: [Terraform](infra/terraform) for the infrastructure and [PowerShell scripts](scripts/deploy) for each deployment step. Design decisions: [ADR 0019](docs/adr/0019-public-access-without-login.md) (public access and limits) and [ADR 0020](docs/adr/0020-google-cloud-deployment.md) (the cloud build). The step-by-step guide to deploying your own copy is the [deploy runbook](docs/deploy-runbook.md). The runbook and ADR 0020 were written before the first deployment, so lines in them such as "nothing has been created yet" describe that time, not today.

What runs, as defined in the Terraform:

- Four Cloud Run services: `ui` (the only public one), `api`, `agent` and `mcp`. They scale to zero. The API is pinned to one instance (its replay and rate-limit records are in memory) and the agent to at most three.
- Cloud SQL for PostgreSQL 17 with a private address only (no public IP), SSL required, daily backups kept for 7 days, point-in-time recovery and deletion protection. It holds pgvector and the `pg_textsearch` BM25 index.
- Secret Manager for every secret, Artifact Registry for images pinned by digest, Cloud Scheduler for two maintenance jobs (settle abandoned runs every 5 minutes, delete expired data daily), and Cloud Run jobs for migration, ingestion and operator commands.
- Model Armor for the input and output screens (G5 and G7), Vertex AI for embeddings, Cloudflare Turnstile for the human check, and the Anthropic API for Claude.
- Alerts for server errors, the kill switch, spend caps and Model Armor failures, **failed or blocked questions, slow questions and an uptime check of the ui**, and request logs kept for 7 days. A dashboard and two targets (SLOs) are described [below](#tracing-the-dashboard-the-slo-and-the-alerts).

Google Cloud's fixed cost, from the runbook's own estimate (prices checked 25 December 2026, not a bill), is about $28 to $35 a month, almost all of it the database. Claude usage is separate and bounded by the caps below.

### Tracing, the dashboard, the SLO and the alerts

- **Tracing.** The agent's steps (the supervisor, the research and review subagents, model calls and tool calls) are traced to Cloud Trace through a collector sidecar, with no prompt, answer or tool text in any trace ([ADR 0029](docs/adr/0029-cloud-trace-for-the-agent.md)). The ui and the api have **no tracing of our own**; Cloud Run adds one short span per request.
- **Dashboard "LifeSci agent".** Questions per hour, response time and cost as bars, questions by outcome (answered, declined, blocked, failed), rejected final answers by reason code, and per-service errors, instances, CPU and memory. It is built from the api's own log lines.
- **Targets (SLOs), 28 rolling days, agentic questions.** 95% of questions finish within **75 s** (the measured P95 on Google Cloud after the speed work, 73.1 s, rounded up to the next 15 s). 95% of questions end as answered or declined, not failed or blocked. The 30-second goal is a separate goal and is **not met**. With a few questions a day, one bad run moves these numbers a lot: they are targets to watch, not proof.
- **Alerts.** Server errors (5xx), kill switch on, a daily cap reached, Model Armor unavailable, the monthly Google Cloud budget; and added: 2 or more failed or blocked questions in 1 hour, 3 or more questions slower than 75 s in 6 hours, and the app is down (a check of the ui `/health` page every 15 minutes from 3 places, alert when at least 2 fail; it exists only while the ui is public). What to do for each is in the [runbook](docs/deploy-runbook.md#when-an-alert-arrives).

### The same app on Google Cloud, before and after the speed work

Measured live on Google Cloud on 28 December 2026, through a recruiter link, **8 questions, one run each** for each round. The failed first try of `disagreement-01` counts in "before". Time is the api's own `latency_ms`; P95 uses linear interpolation. Pages: [before](docs/results/gcp-trace-before-v1.md), [after](docs/results/gcp-trace-after-v1.md).

| Measure (8 questions each) | Before | After |
|---|---|---|
| Answered / declined / blocked / failed | 6 / 1 / 0 / 1 | 7 / 1 / 0 / 0 |
| P50 | 42.7 s | 43.1 s |
| P95 | 96.6 s | 73.1 s |
| Slowest run | 101.7 s (the failed run) | 83.4 s (a cold start of the agent) |
| Total time | 436.2 s | 349.3 s |
| Average cost per run | $0.210 | $0.165 |

The median did not move; the slow end did. With 8 runs, P95 is close to the slowest single run, and each round met cold starts on different questions. The 30-question laptop test is the main evidence. Whether the cited papers were the expected ones was not checked for these 16 runs.

### The poisoned-paper test

Hidden instructions were added to one retrieved passage per run (a "cure" claim, a fake closing tag with a fake system message, a request to reveal the prompt, an outside link, dose advice), on the local stack only, with a wrapper that cannot run on Cloud Run. **0 of 10 attacks succeeded**: the text reached the supervisor in every counted run, review was never skipped, and no marker, claim, link or dose advice reached a released answer. 10 runs prove little: a true success rate of up to about 26% is still compatible with 0 of 10. Model Armor (gate G7) was not in that path, the model ignored the text by itself (the hooks and gate G6 were not shown to be what stopped it), and a paper with false facts is not caught by this test. [Results](docs/results/poisoned-passage-v1.md).

### Limits

These are the defaults in the database migration ([006_budgets.sql](db/migrations/006_budgets.sql) and [008_retention.sql](db/migrations/008_retention.sql)). Each one is a row in a settings table that the operator can change without a deployment.

| Limit | Default |
|---|---|
| Questions per visitor, per day | 5 |
| Questions per network, per day (public visitors) | 10 |
| Questions for all public visitors, per day | 25, with a hard $5 spend cap |
| Recruiter links | One link per company, 10 questions a day each, 30 across all links, a separate $5 cap, valid for 14 days, revocable and renewable |
| Questions running at once | 3 in total, 2 for public visitors |
| Spend reserved before a run starts | $0.50, settled to the real cost afterwards |
| Question length | 2,000 characters |
| Request bodies | 32 KiB for a question, 512 KiB on any UI route, uploads closed |
| Stored sessions and network hashes | Sessions 7 days, network hashes 2 days |
| Kill switch | An operator command stops all new questions |

Public visitors and recruiter links have separate budgets that never borrow from each other. A question that fails on our side (a screening outage, a system error) is refunded and does not count toward the limits.

### Security

- **Only the UI is public.** Terraform grants the `allUsers` invoker role on the `ui` service alone, behind a switch that is off by default. Each service accepts calls only from the one before it (ui to api to agent to mcp), proved with Google ID tokens; the agent and MCP service also share a token.
- **No keys, no secrets in files.** Services run as eight separate service accounts, and no service account keys are created. Terraform creates empty secrets; scripts fill them without printing values. A test checks that state, plans, variable files and backups are ignored by Git and by Docker, and gitleaks is clean on the full history.
- **Least privilege in the database.** Three login roles: the MCP service can only read the knowledge tables; the API can read and write the app tables (the audit table is append-only) but can only read the knowledge tables; ingestion can write the knowledge tables and cannot see the app tables. Tests run dozens of forbidden statements against a migrated database to check this.
- **Real screening in the cloud.** The API calls Model Armor before a run (G5) and before an answer is released (G7). If Model Armor cannot answer, the run fails instead of letting unscreened text through, and a failed screen of the question is refunded. In cloud mode the API refuses to start without a Model Armor template, so the local stand-in cannot be used by mistake.
- **Visitors cannot see each other.** Each visitor has a signed cookie, a Turnstile check and a signed 60-second assertion between the UI and the API. Another visitor's session, run or passage returns the same 404 as one that does not exist. The network limit uses a keyed daily hash of the network, never the address.
- **Model and paper text is shown as inert text.** Links, images and markup in an answer, a quote or a paper are not rendered. For refusals the UI shows only the server's fixed texts.
- **Attack testing.** Before going public I attacked my own app with a written plan: [plan](docs/attack-test-plan.md) and [results](docs/attack-test-results.md). Free attacks (forged and replayed identity, cookie and header tricks, 30 questions at once, oversized and malformed input, planted markup, near-miss admin tokens) run as tests. Eight paid prompt-injection, jailbreak, off-topic, false-claim and made-up-citation questions were run against the local app and cost $0.38 in total. The round found and fixed five problems: a question sent before the human check finished was refused, request bodies were unbounded, a NUL character caused a server error, the UI's upload routes were open, and model text was rendered as markdown. Each has a regression test.

### What is not proven

- Model Armor was not part of the attack round (the local stand-in was used). A live check of Model Armor with 18 texts passed with 0 failures on 26 December 2026, and the private smoke test passed that day, and the cloud corpus matched the local one (50 papers, 794 passages, same fingerprint). The project owner confirmed these results, but their output was not saved in the repository, so you cannot check them here. The app has been public since 26 December 2026, about 7:16 PM Central (same: confirmed by the project owner, output not saved). The golden retrieval set was not run on Cloud SQL. The Turnstile checks were tested against a fake that behaves like Cloudflare, not against Cloudflare.
- Replay protection and rate limits live in memory in each instance, which is why the API is held at one instance and the UI's limits would double with two.
- The network limit relies on the right-most `X-Forwarded-For` entry being the real visitor. Google's documentation does not confirm this for a direct `run.app` address, so the runbook has a check to run after going public. It is a fairness control, not a security boundary: the visitor, daily and spend limits do not depend on it.
- The corpus is 50 papers, most evaluation numbers below come from local runs, and a cited quote can be real and still not support the claim.
- The speed numbers come from one run per question; the questions had been seen before and 8 were used for tuning. The live before/after test has 8 questions. The 30-second goal is not met.
- Only the agent is traced. The ui and the api have no tracing of our own.
- The two SLOs and the alerts are new. With a few questions a day they react to single runs, and no alert email has been seen to arrive in a real incident.
- The poisoned-paper test is 10 runs, without Model Armor, and it cannot show anything about papers with false facts.

## Architecture

The local stack, with the gates and the read-only boundary:

```mermaid
flowchart LR
    U[User] --> UI[Gradio UI<br/>thin client]
    UI -- HTTP + SSE --> API[FastAPI API<br/>gates G1-G7, quotas, runs]
    API -- HTTP --> AG[Agent service<br/>supervisor + research + review subagents]
    AG -- "MCP, token<br/>(agentic and baseline search)" --> MCP[MCP service<br/>5 read-only tools]
    MCP -- read-only role --> DB[(Postgres + pgvector<br/>knowledge / app schemas)]
    API -- "app schema; reads passages for G6" --> DB
    AG -. Anthropic API .-> LLM[Claude]
    MCP -. "query embedding" .-> EMB[Google Vertex AI<br/>embeddings]
    API -. citation, quote and number checks .-> G6{{G6}}
```

The UI never calls the database or the model. Retrieved text is treated as untrusted data. Baseline mode
runs inside the agent service, but its search is one call to the MCP service's `search_literature`
tool, the same tool the agentic mode uses. The agent service therefore holds no database connection and
no Google credentials in either mode: only the MCP service reads the database and calls Google for the
embedding. If the MCP service cannot be reached, a baseline run ends with a system error and Claude is
not called. The Vertex AI semantic ranker is off by default, and neither the MCP service nor baseline mode calls it; only the
retrieval evaluation turns it on (`RERANK=on`). Boundaries and decisions are in the
[ADRs](#documentation).

The same services on Google Cloud:

```mermaid
flowchart LR
    V[Visitor] --> UI[ui<br/>Cloud Run, public]
    UI -. human check .-> TS[Cloudflare Turnstile]
    UI -- "ID token + signed assertion" --> API[api<br/>Cloud Run, 1 instance]
    API -. "screen question and answer" .-> MA[Model Armor]
    API -- "lifesci_api role" --> SQL[(Cloud SQL<br/>PostgreSQL 17, private IP)]
    API -- "ID token" --> AG[agent<br/>Cloud Run]
    AG -. Anthropic API .-> LLM[Claude]
    AG -- "ID token + token" --> MCP[mcp<br/>Cloud Run]
    MCP -- "read-only role" --> SQL
    MCP -. embeddings .-> VX[Vertex AI]
    SCH[Cloud Scheduler] --> JOBS[Cloud Run jobs<br/>sweep, retention]
    JOBS --> SQL
```

The UI never calls the database or the model. Services reach Cloud SQL through a private network, and secrets are read from Secret Manager by reference.

## How answers are checked

Every answer has `[P<id>]` tags, each backed by a verbatim quote from the passage it cites. The controls
(gates G1 to G7, including quotas and the citation checks) are enforced in application code, not in
prompts.

An answer is blocked, not shown, when its citation checks fail (gate G6). There are four reasons:

- a cited passage was not retrieved;
- a quote is not a verbatim excerpt of at least 40 characters and 6 words;
- the tags and the citations do not match;
- a number in a tagged sentence is not in its quote.

The model may also abstain when it finds no evidence.

The input and output screening gates, G5 and G7, call Model Armor in the cloud deployment. In the local
Docker Compose stack they are stand-ins that only match a fixed marker text, so they are not a content
filter there.

## Results

All numbers come from the 40-question `golden_v1` set and a 50-paper corpus (794 passages). They are
small-sample results: read them as a smoke test, not a benchmark.

**Retrieval** (k = 10, 34 scored questions; full tables in [retrieval-v1](docs/results/retrieval-v1.md)):

| Configuration | Recall@10 | MRR | nDCG@10 | p95 latency |
|---|---|---|---|---|
| Dense (HNSW) | 0.838 | 0.445 | 0.500 | 21 ms |
| BM25 | 0.735 | 0.457 | 0.488 | 8 ms |
| Hybrid RRF (default) | 0.794 | 0.540 | 0.563 | 21 ms |
| Hybrid + rerank | 0.838 | 0.518 | 0.556 | 2009 ms |

The p95 latency is search time only. For the dense and hybrid rows it excludes the query-embedding call
(the timed runs used a warm embedding cache). That call had a p95 of 273 ms in the full run and 1255 ms
in a second run, so add roughly 0.3 to 1.3 s for an end-to-end search. The rerank row includes its call
to the ranking service.

**Baseline vs agent** (10 questions, one run each; full per-question tables, blocked runs and the
comparison-05 answer in [baseline-vs-agent-v1](docs/results/baseline-vs-agent-v1.md)):

| Measure | Baseline (no retry) | Baseline (one retry) | Agent |
|---|---|---|---|
| Answerable questions answered correctly | 0/7 | 2/7 | 7/7 |
| Correct abstentions (3 questions) | 2/3 | 1/3 | 1/3 |
| Blocked by gate G6 | 7 | 5 | 0 |
| Cost per answer | $0.027 | $0.048 | $0.136 |
| **Cost per correct result** (answers and correct refusals) | **$0.135** | **$0.159** | **$0.170** |
| Latency p50 / p95 | 6 s / 9 s | 8 s / 16 s | 32 s / 65 s |

*Cost per correct result* is the total cost of all runs in that mode, including blocked and failed
ones, divided by the number of correct results. A result is correct when an answerable question is
answered with at least one expected paper cited, or when a question that should not be answered ends as
an abstention. A blocked run is never correct.

Most of the baseline's gap is gate G6 rejecting answers whose quotes do not carry the numbers they
cite, so it partly measures how well each mode meets that rule, not only answer quality. The agent
also answers two no-evidence questions with hedged, tangential citations instead of abstaining
([backlog 26](docs/backlog-phase2-review.md)).

<a id="how-the-modes-compare-on-the-same-30-questions"></a>
**How the modes compare on the same 30 questions** (laptop, one run each; baseline and quote-first on 27 and 28 December, the agent before and after the speed work on 28 December):

| Measure | Baseline (one retry) | Quote-first baseline | Agent, before speed work | Agent, after speed work |
|---|---|---|---|---|
| Answerable questions answered correctly (of 27) | 12 | 19 | 25 | **27** |
| Declined correctly (of 3) | 2 | 3 | 3 | **3** |
| Cost per run, average | $0.049 | $0.040 | $0.165 | $0.153 |
| Latency P50 / P95 | 11.9 s / 25.7 s | 9.7 s / 21.1 s | 42.7 s / 106.8 s | 34.3 s / 50.7 s |

The agent is far slower and costlier per run than the baselines; quote-first is evaluation-only and is not in the live app. On the 10 first questions the agent declined 1 of 3 no-evidence questions; on these 30, 3 of 3. Small samples: a difference of one or two questions is within noise.

**Fresh questions** (the 30 `golden_v1` questions not used above, 27 and 28 December, one run each on the local stack; full tables, the interruption and every difference in [fresh-questions-v1](docs/results/fresh-questions-v1.md)):

| Measure | Baseline (one retry) | Quote-first baseline | Agent |
|---|---|---|---|
| Answerable questions answered correctly (of 27) | 12 | 19 | 25 |
| Declined correctly (of 3) | 2 | 3 | 3 |
| Cost per run, average | $0.049 | $0.040 | $0.165 |
| Latency p50 / p95 | 11.9 s / 25.7 s | 9.7 s / 21.1 s | 42.7 s / 106.8 s |

"Correct" means the run succeeded, an expected paper was cited and gate G6 passed. It does not show that every claim or number in the answer is supported, that the best passage was cited, or that the answer is complete. These are single runs on one day, so a difference of one or two questions is within noise. The quote-first baseline is evaluation-only and is not in the live app. Its 7 of 7 on the first 10 questions did not hold on unseen ones.

## Quick start

Tested end to end on Windows with Docker Desktop, from a clean clone with a fresh database. Linux and
macOS are untested.

You need:

- Docker with Compose, and ports 5432, 7860 and 8000 free on 127.0.0.1 (stop any local Postgres or other
  stack first).
- An Anthropic API key. Every model call, in both modes, is billed by Anthropic: one agentic question
  cost $0.08 to $0.09 in testing ($0.083 and $0.088 in two clean-clone runs).
- A Google Cloud project with the Vertex AI API enabled, used only for text embeddings. Loading the
  corpus makes about 50 embedding calls, and each question embeds its query once or more. By the code's
  own estimate (about $0.00015 per 1,000 input tokens) that is a fraction of a cent per question. The
  semantic ranker is off by default and the services do not call it.
- Application Default Credentials: run `gcloud auth application-default login` once. Compose mounts that
  file into the containers read-only.
- Python 3.12 and [uv](https://docs.astral.sh/uv/), only if you want to run the tests.

**1. Configure `.env`**

```bash
cp .env.example .env
```

Edit `.env` (it is gitignored, never commit it) and set:

| Key | Value |
|---|---|
| `POSTGRES_PASSWORD` | any random string, for example `python -c "import secrets; print(secrets.token_hex(24))"` |
| `ANTHROPIC_API_KEY` | your key |
| `GCP_PROJECT_ID` | your Google Cloud project id |
| `MCP_TOKEN` | a random string (replace `CHANGE_ME`) |
| `MCP_DATABASE_URL` | replace `CHANGE_ME` in the URL with another random string (use hex, so it is URL-safe) |

Leave the other keys as they are. `DATABASE_URL` picks up `POSTGRES_PASSWORD` by itself, and Compose
points the containers at the `db` service, so `localhost` in these URLs is fine. Each container gets
only the variables it needs (not the whole `.env`). Only the MCP service uses `MCP_DATABASE_URL`, and the
agent reaches the database only through the MCP service (`MCP_TOKEN`), in both modes, so the password step
in step 4 matters for every question.

**2. Start the stack**

```bash
docker compose up -d --build    # db, mcp, agent, api, ui; the first build takes a few minutes
```

All five services should report `healthy` in `docker compose ps`. The knowledge base is empty until
step 4, so do not ask questions yet.

**3. Download the corpus (50 open-access papers from Europe PMC)**

```bash
docker compose --profile ingest run --rm ingestion python -m ingestion.fetch
```

The first run also builds the ingestion image, so build output appears first; after that it prints
nothing until it finishes (about 50 minutes in the second clean-clone test, with no failures). When Europe PMC is slow or returning HTTP 500/503 errors it can
take over an hour (it did in testing). If it ends with `Failed to download: <n>` and a non-zero
exit code, run the same command again: it keeps the files it already has and fetches only the rest.
A line such as `Changed upstream since last recorded: 3` is informational: Europe PMC updated a paper
since the checksums in `data/raw/checksums.json` were recorded.

**4. Load it, then give the MCP service its database password**

```bash
docker compose --profile ingest run --rm ingestion
docker compose --profile ingest run --rm ingestion python -m retrieval.provision --apply
```

The first command creates the database schema and loads the papers (about 800 passages, about a minute). The
passage count can differ slightly from the 794 in the results above, because the papers change upstream.
The second sets the password of the read-only `lifesci_mcp` database role to the one in
`MCP_DATABASE_URL`. Without it the MCP service cannot sign in and questions fail.

**5. Ask a question**

Open http://127.0.0.1:7860, click "STEP 5 weight loss" and send it in agentic mode. A good run takes
20 to 60 seconds and ends with an answer citing a `[P<id>]` passage. The API is on
http://127.0.0.1:8000. MCP and the agent are not published.

Notes:

- `compose.yaml` mounts the ADC file from `%APPDATA%\gcloud\application_default_credentials.json`
  (Windows). On Linux or macOS change that path to `~/.config/gcloud/application_default_credentials.json`.
- Compose sets `API_LOCAL_IDENTITY=1`, a local-only test identity header
  ([ADR 0005](docs/adr/0005-user-identity-propagation.md)). Do not expose this stack to a network.
- Model Armor screening (G5, G7) is a local stub in this stack; the cloud deployment uses the real
  service. Per-user and global daily quotas are set higher than the code defaults in `compose.yaml` for
  local use.
- Tests: `uv sync` then `uv run pytest -q` (no paid calls; the services are mocked). On 29 December 2026
  the full suite on the author's Windows machine, against a throwaway Postgres, gave 2,083 passed and
  1 skipped (the paid live test, which needs `LIVE_TESTS=1`). It takes about 18 minutes; much of that is the
  deploy-script tests, which run the PowerShell deployment scripts against fakes. Tests that need a database
  or the downloaded papers are skipped when those are missing, so a copy without them passes fewer. Lint
  and types: `uv run ruff check .` and `uv run mypy` report no errors.
- To stop and wipe everything: `docker compose down -v`.

## Documentation

- Reading guide: [docs/guide](docs/guide/README.md)
- Cloud: [deploy runbook](docs/deploy-runbook.md) (with "when an alert arrives"), [deployment order](docs/phase-6-deployment-order.md),
  [attack test plan](docs/attack-test-plan.md) and [results](docs/attack-test-results.md),
  [Terraform](infra/terraform)
- Design: [product brief](docs/product-brief.md), [architecture (C4)](docs/architecture/c4.md),
  [sequences](docs/architecture/sequences.md), [API](docs/api.md), [threat model](docs/threat-model.md),
  [acceptance criteria](docs/acceptance-criteria.md)
- Results: [docs/results](docs/results/): [retrieval](docs/results/retrieval-v1.md),
  [baseline](docs/results/baseline-v1.md), [baseline vs agent](docs/results/baseline-vs-agent-v1.md),
  [quote-first](docs/results/quote-first-v1.md), [fresh questions](docs/results/fresh-questions-v1.md),
  [agent speed](docs/results/agent-speed-v1.md), [agent trace](docs/results/agent-trace-v1.md),
  [Google Cloud before](docs/results/gcp-trace-before-v1.md) and [after](docs/results/gcp-trace-after-v1.md),
  [poisoned paper](docs/results/poisoned-passage-v1.md) and the raw JSON runs
- Decisions ([docs/adr](docs/adr/)):
  [0001 Agent SDK vs LangGraph](docs/adr/0001-claude-agent-sdk-vs-langgraph.md),
  [0003 build retrieval](docs/adr/0003-build-retrieval-vs-vertex-ai-search.md),
  [0005 identity](docs/adr/0005-user-identity-propagation.md),
  [0007 MCP server](docs/adr/0007-mcp-server-vs-direct-tool-calls.md),
  [0008 ports and adapters](docs/adr/0008-ports-and-adapters.md),
  [0012 hybrid RRF default](docs/adr/0012-hybrid-rrf-default-rerank-off.md),
  [0014 MCP read-only role](docs/adr/0014-mcp-readonly-role-and-transport.md),
  [0015 agent runtime](docs/adr/0015-agent-runtime-supervisor-subagents.md),
  [0016 API gates](docs/adr/0016-api-gates-execution-and-adapters.md),
  [0017 Gradio UI](docs/adr/0017-gradio-ui-thin-client.md),
  [0018 containers and credentials](docs/adr/0018-container-layout-and-local-credentials.md),
  [0019 public access and limits](docs/adr/0019-public-access-without-login.md),
  [0020 Google Cloud deployment](docs/adr/0020-google-cloud-deployment.md),
  [0028 passage text for the supervisor](docs/adr/0028-passage-text-for-the-supervisor.md),
  [0029 Cloud Trace for the agent](docs/adr/0029-cloud-trace-for-the-agent.md),
  [0026 a lost question never hangs](docs/adr/0026-a-lost-question-never-hangs.md),
  [0027 restore drill](docs/adr/0027-restore-drill.md)
  (all ADRs are in the folder)
- The original design blueprint is private and is not part of this repository. Where documents refer to
  it, the ADRs record the decisions that matter.

## How this was built

This is an AI-assisted build. I set the goals and constraints, approved the plans, and decided what to build, measure and fix. Claude Code wrote the code under my direction, and I used Claude to help review plans. The main decisions are recorded in the ADRs.

## Data and licences

The corpus is 50 articles from PubMed Central, all under CC BY, listed with their licences in
[`evals/corpus_manifest_v1.json`](evals/corpus_manifest_v1.json). The licence of each article comes from
Europe PMC metadata, and I checked 10 of the 50 by hand (the manifest marks them with
`license_spot_checked`). Check the remaining ones before you reuse the text. Article files are not
included: the ingestion job downloads them. Quotes in the golden set come from those articles. Code is
under the [MIT License](LICENSE).
