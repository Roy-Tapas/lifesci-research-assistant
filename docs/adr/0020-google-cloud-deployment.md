# 0020: Google Cloud deployment: Terraform, Model Armor adapter, service identity and secrets

## Status

Accepted on 2026-12-26.

The resources were created on Google Cloud on 25 and 26 December 2026 (the deployment fixes in the git log of those days, for example `30bf04e`, `8f97dca` and `91badb6`, were made against the real services) and the app has been public since 26 December 2026, about 7:16 PM Central (confirmed by the project owner, output not saved in the repo). The text below keeps the plan as it was written on 25 December; the decisions in it were followed, and the runbook records what changed on the way.

## Date

2026-12-25

## Context

[ADR 0019](0019-public-access-without-login.md) set the public-access design and listed what must exist before going public. This ADR records how the cloud side is built: the infrastructure, the real safety screening (G5 and G7), how services prove who they are to each other, and how secrets and operator commands reach the cloud without passing through logs, files or Terraform state. Rules: [CLAUDE.md](../../CLAUDE.md) (mandatory controls live in code; never create cloud resources without asking; no secret printed), [phase-6-deployment-order.md](../phase-6-deployment-order.md) and [the runbook](../deploy-runbook.md). Project `your-gcp-project-id`, region `us-central1`.

## Options considered

| Topic | Options | Chosen |
|---|---|---|
| Infrastructure as code | Terraform; gcloud scripts; console clicks | **Terraform** with local state: repeatable, shows a plan, tears down cleanly |
| Secret values | Terraform creates versions (`secret_data`, or write-only variables); scripts add them | **Scripts add them**: Terraform creates empty secrets, so no value is in a file or the state |
| Database password | Terraform `google_sql_user.password`; IAM database auth; a script sets it | **A script sets it** through the Cloud SQL API and stores the URL; Terraform never sees it |
| MCP role password | Generated on the laptop; generated in a job | **In the migration job**, stored straight into Secret Manager; it never reaches the laptop |
| Service-to-service auth | Shared token only; IAM ID tokens; internal ingress | **IAM ID tokens** from the metadata server (new `cloudauth` package) plus the existing MCP token as a second check |
| Scheduler to maintenance | HTTP to the api with a bearer token; Scheduler starts Cloud Run Jobs | **Jobs**: no admin token exists in the cloud, so the api's admin routes stay 404 |
| Operator commands | Laptop to database (impossible, private IP); Cloud Run Job | **Cloud Run Job** (`lifesci-admin`) started by `api.admin --remote`; link secrets are made on the laptop |
| Screening adapter | Model Armor REST; client library; keep the stub | **Model Armor REST** with a metadata-server access token: no new Google library, easy to fake |
| Database size | `db-f1-micro`; `db-g1-small`; `db-custom-1-3840` | **`db-g1-small`**, a variable; the corpus is about 800 passages, but 0.6 GB for PostgreSQL 17 with two extensions is unproven |
| Public exposure | Load balancer and Cloud Armor; public Cloud Run URL | **Public Cloud Run URL for the ui only**, behind a Terraform switch that is off |

## Decision

### Model Armor adapter

`ModelArmorScreener` implements the existing `Screener` port. It calls `sanitizeUserPrompt` before the run (G5) and `sanitizeModelResponse` before release (G7) against one template, `lifesci-screening` (hate speech, harassment and sexually explicit at medium and above, dangerous content at high only so ordinary dose questions pass, prompt injection and jailbreak at medium and above, malicious URLs; Sensitive Data Protection off; CSAM on by default). It passes only when the answer is `NO_MATCH_FOUND` **and** the invocation is `SUCCESS` with no error code and no skipped filter. `MATCH_FOUND` flags the text even when the run was partial. A timeout, HTTP error, token failure, unreadable body, `PARTIAL` or `FAILURE`, an error code, an empty text or a text over 100,000 characters (Model Armor accepts about 262,000) raises `ScreeningUnavailableError`, which the service already treats as a system error: the question is refunded (G5, after the sweep finds it unscreened) or the run fails (G7). Nothing is logged but the reason class; never the text, token or response.

**Cloud mode refuses the stand-in.** `Settings` raises if `K_SERVICE` is set and `MODEL_ARMOR_TEMPLATE` is not, so the api does not start; `build_screener` repeats the check. Locally the stand-in stays and nothing changes. A test base URL exists only with `LIFESCI_ALLOW_FAKES=1`, which a test keeps out of the Terraform files.

### Service identity

On Cloud Run the ui, api and agent attach `Authorization: Bearer <ID token>` to calls to the next service (audience: its URL), taken from the metadata server and cached. Terraform grants `roles/run.invoker` only along ui to api to agent to mcp. The Claude Agent SDK's MCP connection gets the header when each run starts. Local runs send nothing extra.

### Terraform

`infra/terraform`: APIs; Artifact Registry with cleanup (five newest versions); a VPC, a subnet for Direct VPC egress (private ranges only, no NAT) and private services access; Cloud SQL PostgreSQL 17 Enterprise, zonal, private IP only, SSL required, `cloudsql.enable_pg_textsearch`, daily backups kept 7, point-in-time recovery, deletion protection in Terraform and in the instance, disk growth capped at 20 GB; eight service accounts (ui, api, agent, mcp, migrate, ingest, ops, scheduler), no keys; seven empty secrets with per-secret access; the Model Armor template; four Cloud Run services; five jobs (`migrate`, `ingest`, `admin`, `sweep`, `retention`); two Scheduler jobs; `_Default` log retention of 7 days and an exclusion of non-5xx request logs (they hold client IPs); alerts for 5xx, kill switch, caps and Model Armor failures; an optional budget. Services are created only when `images` (pinned by digest) is set, so the foundations come first. Limits: api exactly 1 instance (validated), agent at most 3, ui and mcp at most 2, minimum 0, concurrency 20, 1, 40 and 10, timeout 300 s, startup CPU boost, `/healthz` probe. The agent has no VPC attachment: it needs no database and reaches Claude directly.

**The public switch.** `ui_public` (default false) creates the single `allUsers` invoker binding, on the ui. `go-public.ps1` and `pause-demo.ps1` flip it with typed confirmation for going public.

### Scripts and secrets

PowerShell scripts in `scripts/deploy` do each step; every step that spends money or can lose data waits for a typed word. `03-add-secrets.ps1` generates what can be generated and reads the rest with hidden input; values go only inside HTTPS requests. `04-build-push.ps1` pins digests in an ignored file. Backups, state, plans and variable files are ignored by Git and by Docker and checked by a test and by the pre-flight script.

### Database roles (least privilege)

Migration 009 adds two login roles next to the read-only `lifesci_mcp` (ADR 0014). **`lifesci_api`**, used by the api service and the operator, sweep and retention jobs, can read and write the `app` tables (the audit table is append-only: no update, no delete), and can only `SELECT` from `knowledge`. It owns nothing, has no `CREATE` anywhere, no `TRUNCATE`, and cannot edit papers, passages or synonyms. **`lifesci_ingest`**, used by the ingestion job, can read and write `knowledge` and has no access to `app`. Default privileges give tables added by later migrations the same rules. Only the migration job reads the owner URL (`database-url`); it sets the three passwords itself and stores each URL in its own secret (`mcp-database-url`, `api-database-url`, `ingest-database-url`), so no password reaches a laptop. The role tests in `packages/retrieval/tests/test_app_roles.py` run about fifty forbidden statements against a migrated database; the local cloud-mode check runs the api image as `lifesci_api`, repeats the forbidden statements, and runs the real `stats`, `sweep` and `retention` commands as that role.

### Embedding permission

Terraform creates the custom role `lifesciEmbeddingCaller` and binds it to the mcp and ingestion accounts in place of the predefined Vertex AI user role. It holds only `aiplatform.endpoints.predict`, the permission that Google's [Vertex AI IAM permissions](https://docs.cloud.google.com/vertex-ai/docs/general/iam-permissions) and [access-control](https://docs.cloud.google.com/vertex-ai/docs/general/access-control) pages name for calling a model, and for which they show a one-permission custom role. **The pages never mention embedding models, so it is unconfirmed that this permission is enough for `embed_content`** (the list is the variable `embedding_permissions`; a 403 names any missing permission and the runbook says how to add it). The predefined role is not used as a fallback because it also lets a caller list endpoints and change publisher-model settings.

### Papers

The cloud ingestion job does not download papers. `python -m ingestion.stage push` (laptop, your login) checks the 50 local files against the committed `checksums.json` and copies them to a private, versioned bucket (`your-gcp-project-id-corpus`, public access prevention enforced, uniform access, no public member). The job runs `ingestion.stage pull`, which refuses any file whose SHA-256 differs, any extra file, and a count other than 50, then runs the unchanged pipeline, so the chunks are identical to the local ones. Only the ingestion account may read the bucket. The cloud asks Vertex AI for the vectors again, so vectors are the same model's output, not a byte copy; `admin stats` prints a fingerprint of every passage's id, section, order and text hash, and `08-compare-corpus.ps1` compares local and cloud. The papers are not in Git (`data/raw/*` is ignored; only `checksums.json` is tracked) or in any image (`.dockerignore`).

## Consequences

### Positive

- Every mandatory control for going public now exists in code and in files: screening, identity chain, caps, retention, alerts.
- No secret value exists in any file, state, log or command line by design, and tests hold that in place.
- A mistake is cheap to reverse: one switch makes the ui private again; one script removes everything.
- The cloud-mode path is tested locally with fakes before any spend.

### Negative

- Terraform state is local: losing the file means manual cleanup (resources are labelled and the names are fixed). The runbook asks you to back it up outside Git.
- A role mistake in a later migration (a new table that must be read-only for the api) needs its own `REVOKE`; the default privileges are broad on purpose for `app`.
- The database is the whole fixed cost (about $27 a month) and cannot be paused.
- `db-g1-small` is outside the Cloud SQL SLA.
- Two token checks between agent and mcp (IAM and the shared token) is deliberate redundancy.

### Risks

- **`pg_textsearch` or PostgreSQL 17 does not work on the chosen tier.** Mitigation: the migration job fails at the BM25 index before anything is public; choose a larger tier; the full-text fallback needs paid retrieval re-checks.
- **Client address position in `X-Forwarded-For` on Cloud Run is unconfirmed.** Google's pages do not state it for a direct `run.app` address (checked 2026-12-26; see the runbook, step 13). Mitigation: a runbook check right after going public that counts today's network hashes without showing any address; the setting `UI_TRUSTED_PROXY_HOPS`.
- **Model Armor filters misjudge medical wording.** Mitigation: the live question set is run before going public; dangerous content is high-only.
- **The Model Armor template schema or an alert filter is refused at apply time.** Mitigation: validated by Terraform's schema; the first apply shows the exact message and each resource is independent.
- **The embedding custom role is too narrow.** Mitigation: the first ingestion run fails with a 403 that names the permission; add it to `embedding_permissions`.
- **Local state lost.** Mitigation: back it up; teardown by name is possible.

## Evidence

Status on 2026-12-27. "Not shown" means no record is in the repository.

- Local cloud-mode check with fakes: [deploy/cloud-check](../../deploy/cloud-check) (all five images started in cloud mode; fake metadata server and fake Model Armor).
- Static tests: `deploy/tests/test_cloud_files.py`. Adapter tests: `apps/api/tests/test_model_armor.py`.
- After deployment: the live screening results (18 texts, 0 failures, passed on 26 December: confirmed by the project owner, output not saved in the repo), the private smoke test (passed on 26 December: confirmed by the project owner, output not saved in the repo), the backup restore rehearsal (a restore and clean-up are recorded in `backups/restore-drill/last-drill.json`, see [ADR 0027](0027-restore-drill.md); the record holds no comparison result) and the passage count on Cloud SQL (50 papers, 794 passages and the same fingerprint as the local database: confirmed by the project owner, output not saved in the repo).
- Problems found on the real deployment, each fixed and recorded: the agent's startup probe ([ADR 0022](0022-startup-probes-check-liveness-only.md)), health paths through `run.app` ([ADR 0023](0023-health-paths-through-run-app.md)), the page root behind the proxy ([ADR 0024](0024-ui-root-follows-the-browsers-address.md)), ingestion running migrations without DDL rights (runbook, troubleshooting) and a lost question ([ADR 0026](0026-a-lost-question-never-hangs.md)).

## Revisit when

- Model Armor changes its response fields, limits or price.
- `pg_textsearch` or the tier behaves differently on the real instance.
- The api needs more than one instance (move replay records to the database first).
- A load balancer or Cloud Armor is added (the client-address rule changes).
