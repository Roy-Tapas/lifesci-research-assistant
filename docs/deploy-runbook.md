# Deploy runbook: Google Cloud, step by step

For the project `your-gcp-project-id`, region `us-central1`. Written for someone who has not used Terraform or Cloud Run before. Design: [ADR 0019](adr/0019-public-access-without-login.md) and [ADR 0020](adr/0020-google-cloud-deployment.md). Order and rollback: [phase-6-deployment-order.md](phase-6-deployment-order.md).

> **Update, 27 December 2026.** This runbook was written on 25 December, before anything existed on Google Cloud. The resources were then created by following it, and the app has been live since 26 December (owner's statement; [ADR 0019](adr/0019-public-access-without-login.md), [ADR 0020](adr/0020-google-cloud-deployment.md)). The steps below are kept as the record of how it was built, and the problems met on the way are in step 9a-fix and "If a check or a question fails". Treat "nothing has been created" and "not enabled" below as the state **before** the first deployment. The repository holds no saved output of the deployment steps. The project owner confirmed that the app has been public since 26 December 2026 (about 7:16 PM Central), that the live Model Armor check passed that day with 18 texts and 0 failures, that the smoke test passed, and that the cloud papers matched the local ones (50 papers, 794 passages, same fingerprint): confirmed by the project owner, output not saved in the repo. I cannot show the other steps' results; I did not inspect the live Google Cloud project in this pass. To release a new database migration to the running app, see ["Release a new database migration"](#release-a-new-database-migration). To check what exists now, run `scripts\deploy\status.ps1` (read-only).

*As first written:* **Nothing in the cloud has been created yet.** Everything below was prepared and tested locally. Each step says what it does, what you should see, what it costs, and what to do if it fails. Steps marked **YOU ONLY** cannot be done by a script or by Claude: they need your accounts, your decisions or your typing.

## The ideas in one minute

| Word | Meaning |
|---|---|
| **Terraform** | A program that reads the files in `infra/terraform` and creates what they describe. It shows a *plan* first. Nothing changes until you confirm. |
| **Cloud Run** | Runs a container when a request arrives and stops it (and the bill) when idle. We run four **services** (ui, api, agent, mcp) and some **jobs** (run once, then stop). |
| **Cloud SQL** | The managed Postgres database. It bills by the hour **even when nobody uses the demo**. It is the main cost. |
| **Secret Manager** | Stores passwords and keys. Terraform creates empty secrets; `03-add-secrets.ps1` fills them without showing the values. |
| **Digest** | The exact fingerprint of an image (`@sha256:...`). Deploys use digests, never tags, so what you tested is what runs. |
| **Model Armor** | Google's safety screen for the question (G5) and the answer (G7). If it cannot answer, the question fails safely and does not count. |

Rules the scripts keep for you: only the **ui** can ever be public, and only after you run `go-public.ps1`; the **api** never has more than 1 instance and the **agent** never more than 3; no secret is ever in a file, in Terraform state, in a log or on a command line; every costly or dangerous step waits for a word you type.

## What it costs

Prices checked on 2026-12-25 in us-central1. Your actual bill depends on use; the demo's daily caps ($5 public, $5 links) bound the **Claude** part. Google Cloud's own part is mostly fixed.

| Part | Per month | How I got it | Source |
|---|---|---|---|
| Cloud SQL `db-g1-small`, Enterprise, zonal, PostgreSQL 17 | **about $25.55** | $0.035 per hour x 730 h | [Cloud SQL pricing](https://cloud.google.com/sql/pricing) |
| SSD storage, 10 GB (can grow to 20 GB, no further) | about $1.70 (up to $3.40) | $0.17 per GB-month ($0.000232877 per GiB-hour) | [Cloud SQL pricing](https://cloud.google.com/sql/pricing) |
| Cloud Storage (the 6 MB corpus bucket, versioned) | under $0.01 | Search results show about $0.020 per GB-month for Standard in Iowa; the free tier was not confirmed, and even at the full rate 6 MB is a fraction of a cent: **[Confirm]** at [Cloud Storage pricing](https://cloud.google.com/storage/pricing) |
| Backups (7 daily) and point-in-time logs | under $1 | $0.08 per GB-month; the corpus is tens of MB. Whether PITR logs bill as storage was not stated: **[Confirm]** | [Cloud SQL pricing](https://cloud.google.com/sql/pricing) |
| Cloud Run services, scale to zero | $0 to about $3 | $0.000024 per vCPU-s, $0.0000025 per GiB-s, $0.40 per million requests; free 180,000 vCPU-s, 360,000 GiB-s, 2 million requests. 55 runs a day of about 60 s stays inside the free amounts | [Cloud Run pricing](https://cloud.google.com/run/pricing) |
| Cloud Run jobs (sweep every 5 min, retention, migrate, ingest, admin) | about $0 | $0.000018 per vCPU-s, free 240,000 vCPU-s; the sweep uses about 70,000 | [Cloud Run pricing](https://cloud.google.com/run/pricing) |
| Direct VPC egress | about $0 | You pay only for network egress, no compute; traffic to Cloud SQL stays in the VPC | [Cloud Run VPC docs](https://docs.cloud.google.com/run/docs/configuring/connecting-vpc) |
| Artifact Registry | about $0.25 to $1 | $0.10 per GiB-month, 0.5 free; five images total about 2.5 GB, the five newest versions kept | [Artifact Registry pricing](https://cloud.google.com/artifact-registry/pricing) |
| Secret Manager | under $1 | 9 secrets, one version each: the first 6 versions are free, then about $0.06 each (about $0.18); 10,000 reads a month free | [Secret Manager pricing](https://cloud.google.com/secret-manager/pricing) |
| Cloud Scheduler | $0 | 2 jobs; 3 free per billing account | [Scheduler pricing](https://cloud.google.com/scheduler/pricing) |
| Model Armor | about $0 | 2 million tokens a month free, then $0.10 per million; 55 questions a day is about 2 million tokens a month at the very most | [SCC pricing, Model Armor](https://cloud.google.com/security-command-center/pricing) |
| Cloud Logging | $0 | 50 GiB a month free; 7-day retention (the default 30 days is also free) | [Observability pricing](https://cloud.google.com/products/observability/pricing) |
| Alerting policies | $0 | Not charged yet; charging starts no sooner than 1 September 2027 | [Observability pricing](https://cloud.google.com/products/observability/pricing) |
| Cloudflare Turnstile | $0 | Free plan, unlimited challenges | [Turnstile plans](https://developers.cloudflare.com/turnstile/plans/) |
| Vertex AI embeddings (one-time ingestion, then one per question) | cents | Price **not checked** in this review: **[Confirm]** in the [pricing calculator](https://cloud.google.com/products/calculator) before running ingestion | |
| **Google Cloud total** | **about $28 to $35 a month**, almost all of it the database | | |
| Claude (Anthropic) | $0 to $50 | The cap you set in the Anthropic console | |

Saving money: `db-f1-micro` (0.6 GB of memory, $0.0105 per hour, about $7.67 a month) is cheaper but is documented as a test and development size, was not confirmed to run PostgreSQL 17 with pgvector and `pg_textsearch`, and has `max_connections` of about 25. The default is `db-g1-small`. To try the smaller one set `db_tier = "db-f1-micro"` in `terraform.tfvars` before step 5. Shared-core types are outside the Cloud SQL SLA. Pausing the demo does **not** stop the database bill; only tearing down does.

## Read-only checks already made (2026-12-25, before the first deployment)

| Check | Result |
|---|---|
| Project `your-gcp-project-id` | active, billing enabled, parent is an organization |
| Billing Budget API, Compute Engine API | not enabled (Terraform enables them) |
| Already enabled | Vertex AI, BigQuery family, Cloud Storage, Logging, Monitoring, Discovery Engine, Service Usage and others. **Cloud Run, Cloud SQL, Secret Manager, Artifact Registry, Model Armor and Scheduler are not enabled.** |
| Org policy: allowed policy member domains | not restricted, so a public Cloud Run URL (`allUsers`) is allowed |
| Org policy: Cloud Run allowed ingress | all allowed |
| Org policy: restrict public IP on Cloud SQL | not set (we use private IP anyway) |
| Org policy: disable service account key creation | **enforced**: good, we create no keys |
| IAM on the project | your account is Owner (`roles/owner`); Vertex AI service agent only |
| Application default credentials | work (used by Terraform) |

Run them again any time with `scripts\deploy\01-check.ps1`.

## Tools

You need these on this computer. Terraform and gitleaks were installed into `C:\Users\<you>\tools\bin` (the scripts find them there); Docker, Git, `uv` and the Google Cloud CLI were already installed.

| Tool | Check |
|---|---|
| Terraform 1.17 | `terraform version` |
| gitleaks 8.30 | `gitleaks version` |
| Docker Desktop (running) | `docker version` |
| Google Cloud CLI | `gcloud version`, and `gcloud auth list` shows your account |

Run every script from the repository folder (`<repository folder>`) like this: `powershell -ExecutionPolicy Bypass -File scripts\deploy\01-check.ps1`. If Windows blocks a script, that flag is the fix.

## The steps

### 1. YOU ONLY: set the Anthropic spend cap

Do this first, before anything can call Claude. In the [Anthropic console](https://console.anthropic.com): set the monthly spend limit to **$50**, turn **auto-reload off**, and turn on email alerts at 50% and 80%. *What you should see:* the limit shown on the billing page. *Cost:* none. *If you cannot find it:* look under Settings, Limits. Do not continue until the cap is on: it is the only hard monthly brake on Claude spend.

### 2. YOU ONLY: create the Cloudflare Turnstile widget

In the [Cloudflare dashboard](https://dash.cloudflare.com), open Turnstile and add a widget named `lifesci`. Widget mode: **Managed** or **Non-Interactive**. Allowed hostnames: you do not know the Cloud Run address yet, so add `localhost` now and add the ui hostname after step 9a (`terraform output service_urls` shows it). Copy two values: the **site key** (public) and the **secret key** (private). Keep the secret key in a password manager; you type it into step 6 and never again. *Cost:* free. *If it asks for a payment card:* you are on the wrong plan; the Free plan needs none.

### 3. YOU ONLY: put your Turnstile site key in your variables file

`infra\terraform\terraform.tfvars` already exists. It was made from the example and filled in with your gcloud account (`operator_members` and `alert_email`), the project, the region and your billing account (found with `gcloud billing projects describe your-gcp-project-id`; the budget alert uses it). Git ignores the file, and it holds no secret. The one value left is a placeholder on purpose:

```
notepad infra\terraform\terraform.tfvars
```

Replace `REPLACE_ME_with_your_turnstile_site_key` with the **public site key** from step 2 (it starts with `0x`). Terraform and `01-check.ps1` both refuse the placeholder, so nothing can be created by mistake. *What you should see:* the file saved. Leave `ui_public = false`. *If you do not want a budget alert or emails:* set `billing_account` or `alert_email` to `""`.

### 4. Check before anything is created

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\01-check.ps1 -RunTests
```

*What it does:* looks for the tools, confirms your login, project and billing, lists the organization policies, checks that `terraform.tfvars` has no placeholder and that Git ignores it and the state, checks Git for backups, state files and secrets (gitleaks), checks your 50 local papers against `data\raw\checksums.json`, runs `terraform fmt` and `validate`, and with `-RunTests` runs pytest, mypy and ruff. It is **read-only**. *Cost:* none. *You should see:* green `ok:` lines and "All checks passed". *If a check fails:* the line says which; the usual causes are a missing tool (install it), the wrong gcloud project (`gcloud config set project your-gcp-project-id`) or a gitleaks hit (it shows the file, never the secret: remove the secret from Git history before going on).

### 5. Create the foundations (costs start here)

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\02-foundations.ps1
```

*What it does:* first enables two free bootstrap APIs, `cloudresourcemanager` and `serviceusage` (Terraform cannot start without them), after you type `ENABLE`; it skips this when they are already on. Then `terraform plan`, then waits for you to type `CREATE`, then creates: the APIs, the Artifact Registry repository, the network (a private subnet and a private address range for the database; no NAT, no load balancer), Cloud SQL PostgreSQL 17 (Enterprise, private IP only, `pg_textsearch` flag, daily backups kept 7, point-in-time recovery, deletion protection), eight service accounts, a **custom role** for embedding calls, the private **corpus bucket** (public access blocked), **empty** secrets, the Model Armor template, log retention (7 days), alert policies and (if you gave a billing account) the budget. It does **not** create any Cloud Run service yet. *Cost:* the database starts billing now (about $26 a month plus disk). *Time:* about 10 to 15 minutes, mostly the database. *You should see:* "Apply complete! Resources: ... added" (about 75) and the next-step line.

*If it fails:*
- "Missing user password for PostgreSQL instance" on `google_sql_user.app`: fixed. Cloud SQL will not create a PostgreSQL user without a password, so Terraform now gives the user a throwaway password that is ephemeral and write-only (`password_wo`): never printed, never in state, plan, Git or a command line, and nobody knows it. Step 6 sets the real password and stores `database-url`. Do not change `password_wo_version` (it must stay 1); to rotate the password run `03-add-secrets.ps1 -Replace database-url`. Terraform 1.11 or newer is needed.
- "API has not been used or is disabled" right after enabling: wait two minutes and run the script again. It is safe to repeat.
- "The tier does not exist" or "not supported for PostgreSQL 17": set another `db_tier` (for example `db-custom-1-3840`, about $49 a month) in `terraform.tfvars` and run again; `gcloud sql tiers list --project your-gcp-project-id` lists what exists once the API is on.
- A quota or permission error: copy the first two lines of the error to Claude. Nothing is half-created in a harmful way; Terraform resumes where it stopped.
- If the **Model Armor template** is rejected, the other resources are unaffected; the message names the field that Google refused.

### 6. YOU ONLY: add the secret values

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\03-add-secrets.ps1
```

*What it does:* generates `mcp-token`, `visitor-assertion-key` and `ui-secret` itself and stores them; asks you to type, with the characters hidden, the **Anthropic API key** and the **Turnstile secret key**; then makes a new database password, sets it on the database user through the Cloud SQL API, waits for Google to finish, and stores `database-url` built from it. Values go inside HTTPS requests from the script to Google and nowhere else: not to a file, Terraform, a log or a command line. A secret that already has an **enabled** version is skipped (use `-Replace <name>` to change one; a misspelt name is refused). *Cost:* within Secret Manager's free amounts. *You should see:* `ok: <name> : value stored` lines, then `ok: database password and database-url agree`, never a value.

*Why the password and the URL cannot drift apart:* before it changes the password the script puts a mark on the `database-url` secret (the annotation `lifesci-db-sync-pending`), and it removes the mark only after the new URL is stored. If anything stops in between (an error, Ctrl+C, a closed window) the mark stays: running the script again redoes the pair with a fresh password, and `05-deploy.ps1` and `run-job.ps1` refuse to use a marked secret (they say "half-written"). Just run `03-add-secrets.ps1` again; it is safe to repeat. Old secret versions are kept (they cost about $0.06 a month each after the sixth).

*If it says a key "does not look like" the right kind:* you pasted the wrong thing; nothing was stored for it. *If the database has no private address:* step 5 did not finish. *If it says a secret does not exist:* step 5 did not finish.

To see which secrets have a value at any time (names and counts only, never a value; changes nothing):

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\status.ps1
```

It also confirms that the foundations are complete: Terraform's state against what must exist, the APIs, Cloud SQL running with a private address, the corpus bucket and the registry.

### 7. Build and push the images

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\04-build-push.ps1
```

*What it does:* scans for secrets (gitleaks default rules, no skipped paths) in the files Git tracks, the untracked files Git does not ignore, everything Docker would copy into the images (the context after `.dockerignore`) and the Git history; it lists file, line and rule, never the value. Local ignored files that no image can contain (`.env`, `.venv`, tfvars, state) are not read. A false positive is allowed one finding at a time with its fingerprint and a reason in `.gitleaksignore`. Then it builds the five images for `linux/amd64` on this computer, pushes them to Artifact Registry, reads each **digest** and writes `infra\terraform\images.auto.tfvars.json` (ignored by Git) plus a record in `infra\terraform\releases\`. It adds a Docker credential helper for `us-central1-docker.pkg.dev` to your Docker settings (no key is created). It does not touch your local containers or volumes. *Cost:* building is free; stored images cost about $0.10 per GB-month. *Time:* 5 to 15 minutes the first time. *You should see:* `<name> -> sha256:...` five times. *If push is denied:* check `gcloud auth list` and rerun `gcloud auth configure-docker us-central1-docker.pkg.dev`.

### 8. Deploy stage 1: the migrate job only

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\05-deploy.ps1 -Stage 1
```

*Why two stages:* Cloud Run refuses to create a service or job that reads a secret with no value yet, and three secrets (`api-database-url`, `mcp-database-url`, `ingest-database-url`) are written by the migrate job. So the migrate job comes first, alone. See [ADR 0021](adr/0021-two-stage-deployment-and-script-tests.md).

*What it does:* checks the five images are pinned by digest and that `database-url` has an enabled version and is not half-written; shows the Terraform plan; **stops if the plan would destroy or replace anything, or touch anything but the migrate job**; asks you to type `DEPLOY`; creates the `lifesci-migrate` job. It is safe to run again (a finished stage says "Nothing to change" and asks nothing), and it refuses to run once the services exist (its plan would delete them). *Cost:* none. *You should see:* "will change 1 resource(s); none is destroyed or replaced", "stage 1 applied".

### 9. Create the schema and the three limited database roles

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\run-job.ps1 -Name migrate
```

*What it does:* checks the job exists and `database-url` is ready, then starts the `lifesci-migrate` job inside the network: runs migrations 001 to 009 (which create `pg_textsearch`, `vector`, the app tables and three limited login roles), sets each role's password to a random value **inside the job**, and stores each URL straight into its secret: `mcp-database-url` (read knowledge only), `api-database-url` (read and write the app tables, read papers, cannot change papers or the schema, cannot edit the audit trail) and `ingest-database-url` (write papers only, no access to app data). Only this job uses the owner login. No password reaches your computer. Afterwards the script checks that all three secrets now have an enabled version. *Cost:* seconds of Cloud Run. *You should see:* the job finishes, then three `ok: ...-database-url : 1 enabled version(s)` lines. *If it fails on `CREATE INDEX ... USING bm25`:* `pg_textsearch` did not work on this database size or version. **Stop.** Do not go on. The fallback is built-in full-text search, which needs the retrieval results re-checked with paid Vertex calls: ask Claude first. *If it says the password step failed:* run it again; it only sets the password if no version is stored yet.

### 9a. Deploy stage 2: the services and the other jobs

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\05-deploy.ps1 -Stage 2
```

*What it does:* refuses to start unless the migrate job exists and **every one of the nine secrets has an enabled version** (it lists each missing one and the script that fills it, and changes nothing). Then it shows the plan, stops if anything would be destroyed or replaced, waits for `DEPLOY`, and creates the four Cloud Run services (all **private**), the `ingest` and `admin` jobs, the `sweep` and `retention` jobs and the two Scheduler jobs. *Cost:* about $0 until used. *You should see:* "Stage 2 will change N resource(s); none is destroyed or replaced" and "stage 2 applied". Now add the ui's hostname (from `terraform -chdir=infra/terraform output service_urls`) to the Turnstile widget (step 2). *If a service fails to start:* the usual cause is a secret with no value or a database that is not ready; the error names the secret. *If the apply stops half-way:* run the same command again.

### 9a-fix. If the agent failed its startup probe (first deployment, 2026-12-26)

*What happened:* the agent's `/healthz` called MCP before the `agent -> mcp` invoker binding existed, so every probe got 503 and Terraform **tainted** `lifesci-agent` (it wants to replace it, which the safety check in `05-deploy.ps1` refuses by design). Fixed in the code: `/healthz` is liveness only, `/readyz` checks MCP ([ADR 0022](adr/0022-startup-probes-check-liveness-only.md)). The failed service holds no data and nothing is running in it.

**Recover without deleting anything**, in this order (PowerShell, from the repository root):

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\04-build-push.ps1
terraform -chdir=infra/terraform untaint 'google_cloud_run_v2_service.app[\"agent\"]'
powershell -ExecutionPolicy Bypass -File scripts\deploy\05-deploy.ps1 -Stage 2
powershell -ExecutionPolicy Bypass -File scripts\deploy\06-smoke-test.ps1
```

1. You must rebuild: the fix is in the agent and api images. Step 7's script rebuilds all five and pins new digests.
2. `untaint` edits only your local state file; it changes nothing in Google Cloud. It tells Terraform "this service is fine, update it" instead of "destroy it and create it again". The `\"` is needed in Windows PowerShell 5.1; without it Terraform sees `app[agent]` and says "Index value required".
3. `05-deploy.ps1 -Stage 2` shows its plan; it must list the agent (and api) as an in-place update, **no** "WOULD DESTROY OR REPLACE". If it lists any, stop and send it to Claude. The check is unchanged and keeps refusing every replacement.
4. The same run creates the invoker bindings that were never created, so MCP stops answering 403.

*Why not delete and recreate:* `deletion_protection = false` on the services would allow it, but deleting is a change in Google Cloud you do not need: Cloud Run creates revision 2 of the same service from the fixed image. Never run `terraform apply -replace` or `taint` on the database (it is protected on purpose).

*Check readiness any time:* `06-smoke-test.ps1` calls `agent/ready` (503 means MCP is unreachable or the invoker binding is missing; `gcloud run services get-iam-policy lifesci-mcp --region us-central1` should list the agent's service account).

### 9b. Upload your 50 papers to the private bucket

The cloud ingestion job does **not** download the papers again (Europe PMC could change a file, and your test results are based on exactly these files). It copies your local files from a private bucket, and checks each against `checksums.json`.

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\07-upload-corpus.ps1
```

*What it does:* checks the 50 files in `data\raw` against the checksums (it stops on any difference), copies them and `checksums.json` to `gs://your-gcp-project-id-corpus/corpus-v1/` with your own login, and lists what is there. The papers never go into Git or an image. *Cost:* about 6 MB stored, a fraction of a cent a month. *You should see:* "50 files verified against checksums.json" and 51 objects listed. *If it says a checksum differs:* a local file changed; do not upload, tell Claude. *If it cannot find the bucket:* step 5 did not finish.

### 10. Load the corpus (a paid step)

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\run-job.ps1 -Name ingest
```

Only the synonym list (knowledge.synonyms; search uses it to expand brand names such as Wegovy to semaglutide) is loaded by `powershell -ExecutionPolicy Bypass -File scripts\deploy\run-job.ps1 -Name ingest -SynonymsOnly` (type `SYNONYMS`). It reads no paper, embeds nothing and makes no Vertex AI call; cost: well under one cent (about 10 seconds of Cloud Run). The full ingest above loads it too.

*What it does:* the `lifesci-ingest` job copies the 50 papers from the bucket, stops if any checksum or the count (50) is wrong, splits them into passages and embeds them with Vertex AI, writing to the database as the `lifesci_ingest` role. It waits for you to type `INGEST`. *Cost:* **a few cents** of Vertex AI embeddings (price not checked: **[Confirm]**) and a few minutes of Cloud Run. The text and chunks are identical to your local ones; the cloud asks Vertex for the embedding vectors again, so they are the same model's output but are not copied bit for bit. *Safe to rerun:* each paper is written in its own transaction, and a paper whose file checksum, pipeline version, chunk version and embedding model are unchanged is skipped before it is parsed or embedded. A rerun therefore adds no duplicates and does not pay again for finished papers; a crash costs at most the one paper in flight. The job runs with `--no-migrate`: its database role cannot create or change tables (migration 009), so the schema is the migrate job's business alone.

*You should see:* the job ends successfully. Then prove the two databases match:

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\08-compare-corpus.ps1
```

It prints the document count, passage count and a fingerprint of every passage's text from your local database and from the cloud, and says "Same 50 papers and the same passages" or stops. *Local value today:* 50 documents, 794 passages, fingerprint `24f112f9425464309487b13d093baf18`. *If the numbers differ:* do not run any evaluation; tell Claude.

*If the job fails with a "403" or "permission" error naming `aiplatform...` (this is the one thing the Google docs do not settle):* the custom role holds only `aiplatform.endpoints.predict`, which Google's documentation names for calling a model; the docs do not say that embedding models need nothing more. Add the permission named in the error to `embedding_permissions` in `terraform.tfvars` (for example `embedding_permissions = ["aiplatform.endpoints.predict", "<the permission in the error>"]`), run `05-deploy.ps1 -Stage 2` again, then run the job again. Do not switch to a broad role. *If the job cannot read the bucket:* run step 9b first.

### 11. Check the screening with real attacks

```
uv run python scripts\run_screening_live.py --template projects/your-gcp-project-id/locations/us-central1/templates/lifesci-screening
```

*What it does:* sends 18 fixed texts (attacks and normal GLP-1 questions, in `evals/screening/live_questions.json`) to Model Armor with your own login. *Cost:* a few hundred tokens, inside the free 2 million. *You should see:* every `flag` line says `got flag`, every `pass` line says `got pass`, "0 failure(s)". A line marked `report` is only for you to read. *If a normal question is flagged:* the template is too strict: tell Claude; do not go public. *If you see `unavailable` or HTTP 403:* give your account the role `roles/modelarmor.user` on the project (Owner may not be enough) and run it again.

### 12. Private smoke test

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\06-smoke-test.ps1
```

*What it does:* proves that without a login every service answers 403, that with **your** identity all four answer healthy and the api reports the database ready, that no service has a public binding, and that the admin job can read the database. It asks no question, so it spends nothing on Claude. *You should see:* all `ok` and "Private smoke test passed". *If an anonymous call returns 200:* a service is public by mistake. Stop, run `pause-demo.ps1` and tell Claude. *If "with a token" calls return 403:* your email is missing from `operator_members`; add it and run step 9a again.

Then **YOU ONLY**: ask one real question through the private ui:

```
gcloud run services proxy lifesci-ui --region us-central1 --project your-gcp-project-id --port 8080
```

and open `http://127.0.0.1:8080`. The first question needs a Turnstile pass, so the widget's hostnames must include `localhost`. *You should see:* a cited answer in under a minute, and the allowance line count down. Stop the proxy with Ctrl+C. (The page works through the proxy because the UI empties Gradio's `root`, [ADR 0024](adr/0024-ui-root-follows-the-browsers-address.md). To re-check it without cloud, run `uv run --with playwright python scripts/ui_browser_check.py`.) *Cost:* one question, about $0.08 to $0.23 of Claude. *If the answer fails:* see "If a question fails" below.

### 13. Go public

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\go-public.ps1
```

*What it does:* reminds you of the four things to confirm, waits for `GO PUBLIC`, then adds the one public binding on the **ui** only and checks that the api, agent and mcp still refuse anonymous calls. *Cost:* the daily caps now apply: at most $5 public plus $5 recruiter links of Claude a day, and at most $50 a month by the Anthropic cap. *You should see:* "ui is public: https://lifesci-ui-...run.app". *If it says the api answered without a token:* run `pause-demo.ps1` at once.

After it: **YOU ONLY**: (a) open the ui address in a private browser window and ask a question; (b) **Check the network limit sees real visitors, not one shared address** (a 2-minute check, no address is logged or shown). *What Google says:* Google's pages do not state, for a direct `run.app` address with no load balancer, which `X-Forwarded-For` entry is the visitor. Checked 2026-12-26: the Cloud Run container contract page does not mention the header; the Cloud Functions [request headers](https://docs.cloud.google.com/functions/docs/reference/headers) page says the *first* entry is "generally" the client; the [load balancer docs](https://docs.cloud.google.com/load-balancing/docs/https) say only the entries the load balancer itself appends (the last two) can be trusted and earlier ones come from the client. So **right-most (`UI_TRUSTED_PROXY_HOPS=1`) is our reading, not a documented fact**, and this check decides. Ask one question from your home network and one from your phone on mobile data (Wi-Fi off), then count today's networks. The database stores only a keyed daily hash of the network, never the address. Connect as in the restore rehearsal below (`gcloud sql connect` or a one-off job) and run:
`SELECT left(network_hash, 6) AS network, count(*) FROM app.runs WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'utc') AT TIME ZONE 'utc' AND network_hash IS NOT NULL GROUP BY 1;`
*To run it for you:* `powershell -ExecutionPolicy Bypass -File scripts\deploy\network-check.ps1` (asks you to type `NETCHECK`; makes a temporary read-only Cloud Run job `lifesci-netcheck` from the pinned api image, prints 6 characters of each hash with a count, and always deletes the job; well under one cent).
*You should see:* two rows, one question each. *One row with both questions:* everyone is counted as one network (the wrong entry, or a platform address): run `pause-demo.ps1` and tell Claude. *No rows:* the UI is not sending the hash: same action. Then ask a second question on your phone, on mobile data: its row must go to 2 while the home row stays 1 (the hash follows the device's network, not the session). What this cannot show is that entries a caller writes into the header stay to the left of the real one; that rests on Google appending the address it sees, so the network limit is a fairness control, not a security boundary: the per-visitor, daily and spend limits do not depend on it. Never paste the header or an address into a log or message; the six characters of the hash are enough; (c) create the first recruiter link (below).

### Make a recruiter link, change a limit, use the kill switch

These run as the `lifesci-admin` job inside the network and print the job's log:

```
$env:GCP_PROJECT_ID = 'your-gcp-project-id'
$env:PUBLIC_UI_URL  = 'https://<your ui address>'
uv run python -m api.admin --remote link create --label "Acme Bio"
uv run python -m api.admin --remote link report
uv run python -m api.admin --remote link revoke --label "Acme Bio"
uv run python -m api.admin --remote link renew  --label "Acme Bio"
uv run python -m api.admin --remote setting public_visitor_limit 5
uv run python -m api.admin --remote kill-switch on        # off to resume
uv run python -m api.admin --remote stats
```

`link create` makes the secret on **your computer**, sends the job only its SHA-256 and a link id, and prints the link once. It is never in a job argument, a log or a Cloud Run setting. Values may use letters, digits, space and `. _ : + @ -` only. Each command takes about 20 to 40 seconds and costs under a cent.

### Pause the demo

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\pause-demo.ps1            # stop anonymous visitors
powershell -ExecutionPolicy Bypass -File scripts\deploy\pause-demo.ps1 -KillSwitch # and the app's own brake too
```

The ui becomes private again within about a minute. Nothing is deleted. The database keeps billing (about $27 a month). Resume with `go-public.ps1` (and `kill-switch off`).

### Roll back

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\rollback.ps1 -Service api    # one service, seconds
powershell -ExecutionPolicy Bypass -File scripts\deploy\rollback.ps1                 # lists releases
powershell -ExecutionPolicy Bypass -File scripts\deploy\rollback.ps1 -Release r20261226-1030-abc1234
```

The first form moves all traffic to the revision before the latest (nothing rebuilds). The `-Release` form re-applies an earlier set of pinned images through Terraform. Database changes are forward-only, so an older image must still work with the newer schema; the migrations in this repo add before they use, so one release back is safe. If answers are wrong, turn on the kill switch first.

### Tear everything down

```
powershell -ExecutionPolicy Bypass -File scripts\deploy\teardown.ps1
```

*What it does:* lists what exists, waits for you to type `DELETE your-gcp-project-id`, turns off the database delete lock, then destroys everything Terraform created. The database, its backups and its data are **gone for good**. It does not delete the project, does not disable APIs and **never touches your local Docker containers or volumes**. Your local database is the master copy of the corpus; re-run steps 5 to 10 to rebuild. *Cost after:* $0 for these resources.

## Backups

- **In the cloud:** Cloud SQL takes a daily automated backup (7 kept) and keeps point-in-time logs for 7 days. Deleting the instance deletes them.
- **Rehearse one restore before going public** with `scripts\deploy\restore-drill.ps1` (see "The restore drill" below). It replaces the older manual clone recipe. Last drill: started 2026-12-27 00:35 UTC from a backup finished 2026-12-26 23:59 UTC (35 minutes old); creating the instance took 199 s and the restore 338 s; the temporary instance was cleaned up at 01:14 UTC (from `backups\restore-drill\last-drill.json`). That record has no comparison result, so it does not show that the restored data matched the live database; the next drill should keep one. The script writes the record to `backups\restore-drill\last-drill.json`.
- **Local dumps** (`backups\*.dump`) are never committed. `.gitignore` blocks `backups/`, `*.dump`, `*.pgdump`, `*.sql.gz`, `*.bak` and `pg_dump*`; `.dockerignore` keeps them out of images; the check script and a test fail if one is ever tracked by Git. If you must share a dump, do it outside Git, and treat it as private: it holds every visitor message.

### The restore drill (practice, about 20 minutes, about $0.05)

A backup is only worth something if a restore works. The drill restores a real backup of `lifesci-pg` into a **new, temporary** instance and compares it with the live database. The live database and the services are never touched. Every command that changes Google Cloud is typed by you; nothing here is run for you. Design: [ADR 0027](adr/0027-restore-drill.md).

1. **Look first (free, read-only):**
   ```
   gcloud sql backups list --instance lifesci-pg --project your-gcp-project-id
   gcloud sql instances describe lifesci-pg --project your-gcp-project-id --format="value(settings.backupConfiguration.pointInTimeRecoveryEnabled)"
   ```
   You need at least one `SUCCESSFUL` backup and `True`. The script refuses to go on without one.
2. **Restore and compare:**
   ```
   powershell -ExecutionPolicy Bypass -File scripts\deploy\restore-drill.ps1
   ```
   It shows the backup (id, time, age), the target `lifesci-pg-drill` (same private network, no public address, same size), the estimated cost, then waits for you to type `RESTORE`. It then creates the empty instance, restores the newest successful backup into it (add `-BackupId <id>` for another), and times both. It refuses any name that is not `lifesci-pg-drill...` and never targets `lifesci-pg`.
3. **The comparison** runs as a one-off Cloud Run job named `lifesci-drill-compare` inside the private network, with the same read-only habits as the other jobs (read-only transactions, the `api-database-url` secret by reference, no password on your computer). It prints **counts and names only**: extensions and versions, the newest migration, the row count of each table in `knowledge` and `app`, and the corpus fingerprint (documents, passages, hash). Never a question, an answer, a secret or a connection string. Labels: `MATCH`; `EXPECTED` for differences in `app` tables (visitors kept asking after the backup) or a later migration; `UNEXPECTED` for anything else (a different extension version, a corpus table, the fingerprint). Any `UNEXPECTED` makes the script stop with exit code 1. Run only the comparison again with `-Compare`.
4. **Clean up (do not forget; the instance bills by the hour):**
   ```
   powershell -ExecutionPolicy Bypass -File scripts\deploy\restore-drill.ps1 -Cleanup
   ```
   You type the exact instance name. It deletes only `lifesci-pg-drill` and the `lifesci-drill-compare` job, then proves `lifesci-pg` is still `RUNNABLE`, at its usual private address, with point-in-time recovery on.

*Cost:* db-g1-small $0.035 per hour plus 10 GB SSD about $0.0023 per hour, so about **$0.04 per hour** and about **$0.90 a day if forgotten**. Restoring a backup and the comparison job add about $0 (**[Confirm]** at [Cloud SQL pricing](https://cloud.google.com/sql/pricing)). *Time:* creating the instance and restoring about 10 to 20 minutes; the script records the real figure. *If it fails half-way:* the record file says where; run `-Cleanup`, then start again. *What it proves and what it does not:* the data comes back and matches. It does not prove the services work against a restored instance (that needs the repoint below). Creating a Cloud SQL instance with a private address and restoring a backup **by id** into it uses documented commands, but the exact behaviour with this network was never run here: **[Confirm]** on the first drill, and copy any error to Claude.

### Release a new database migration

Use this when you add a file to `db/migrations` (for example `010_something.sql`) and the running app must get it. Migrations run only in the `lifesci-migrate` job, which is the only user of the owner login ([ADR 0009](adr/0009-migration-runner.md), [ADR 0020](adr/0020-google-cloud-deployment.md)). Nothing here runs by itself; each command changes the cloud and is typed by you. I wrote this from the scripts and ADRs and did not run it.

**Rules for the file first.**
- A **new file with the next number**. Never edit a migration that was already applied, not even a comment: the runner stores a SHA-256 fingerprint of each applied file and refuses to continue if it changed (`MigrationChecksumError`).
- **Forward only, and add before use.** A migration must keep the *previous* image working, because the old services keep running until the new ones start and a rollback goes back one release. Add a table or a nullable column in one release, and ship the code that needs it in a later release. Remove or rename things one release after nothing uses them.
- **Grants.** The `lifesci_api` and `lifesci_ingest` roles own nothing and get table rights from default privileges (migration 009). A new table that the api must only read, or that the `lifesci_mcp` role must not see, needs its own `GRANT` or `REVOKE` in the same file. Add a test in `packages/retrieval/tests/test_app_roles.py` or `test_mcp_role.py`.

**Steps.**
1. **Try it locally.** On the Compose database run `uv run python -m retrieval.migrate`, then `uv run pytest -q`. For a change that touches data, take a local dump first (`backups\` is ignored by Git).
2. **Check there is a fresh cloud backup:** `gcloud sql backups list --instance lifesci-pg --project your-gcp-project-id` (at least one `SUCCESSFUL` from the last day). For a change that rewrites or deletes data, take an on-demand backup first: `gcloud sql backups create --instance lifesci-pg --project your-gcp-project-id` (see "Real recovery" below for how to restore it).
3. **Build and push new images:** `powershell -ExecutionPolicy Bypass -File scripts\deploy\04-build-push.ps1`. The `lifesci-migrate` job runs the `ingestion` image (`infra/terraform/jobs.tf`), and every image is built from the whole repository (`COPY . /app`), so the new file is inside the new `ingestion` digest that this step pins. It scans for secrets first and writes a release record in `infra\terraform\releases\`.
4. **If the new code needs the new schema (it should not, see the rules), turn the kill switch on first:** `uv run python -m api.admin --remote kill-switch on`.
5. **Apply the new images:** `powershell -ExecutionPolicy Bypass -File scripts\deploy\05-deploy.ps1 -Stage 2`. It shows the plan, refuses a plan that destroys or replaces anything or that would remove the ui's public access, and waits for `DEPLOY`. The migration is **not** run by this step: it only points the `lifesci-migrate` job and the services at the new images.
6. **Run the migration:** `powershell -ExecutionPolicy Bypass -File scripts\deploy\run-job.ps1 -Name migrate`. Each file runs in its own transaction with its record, so a failed file leaves no trace and the job can be run again after a fix. The job then calls `retrieval.provision` without `--rotate`, which leaves a secret that already has a version alone, so the three limited roles keep their passwords and the running services keep working (read from `jobs.tf` and `provision.py`, not run by me).
7. **Check:** `uv run python -m api.admin --remote stats`, then `powershell -ExecutionPolicy Bypass -File scripts\deploy\06-smoke-test.ps1` (it keeps both the private and the public state). Turn the kill switch off if you turned it on.
8. **If it goes wrong:** the kill switch first, then `scripts\deploy\rollback.ps1 -Service api` (or `-Release <name>`). A migration cannot be rolled back; fix it with a new migration, or restore a backup as in "Real recovery" (this loses what was written after it).

### Real recovery: when the live data is wrong or gone

Decide fast, then go slowly. Every step that changes Google Cloud is yours to run.

1. **Stop the damage:** turn on the kill switch (`api.admin --remote kill-switch on`) and, if visitors should not see it, `pause-demo.ps1`. Do not delete anything yet.
2. **Keep what you have:** take an on-demand backup of the broken state (`gcloud sql backups create --instance lifesci-pg --project your-gcp-project-id`, about cents), so you can look at it later.
3. **Pick the point:** read `gcloud sql backups list --instance lifesci-pg --project your-gcp-project-id`, and decide the last moment the data was good (UTC). A daily backup returns the state at about 03:00; point-in-time recovery returns any second in the last 7 days.
4. **Route A, in place (simplest, loses everything after the chosen backup):** `gcloud sql backups restore <BACKUP_ID> --restore-instance lifesci-pg --project your-gcp-project-id`. The address, the roles, the passwords and the secrets stay the same, so the services need no change. It **overwrites** the live data; this is the only route that does not need a repoint. Run the drill first so you have seen a restore work.
5. **Route B, to a new instance (keeps the broken one for study, any second in 7 days):** `gcloud sql instances clone lifesci-pg lifesci-pg-recovered --point-in-time <UTC time like 2026-12-26T10:00:00Z> --project your-gcp-project-id`. Whether a private-IP clone needs extra network flags is **[Confirm]**; if the command asks, copy its message to Claude. The clone keeps the three limited roles and their passwords, but it has a **new private address**, so the three URL secrets (`api-database-url`, `mcp-database-url`, `ingest-database-url`) and `database-url` must point at it, and the services must be redeployed to read them. **There is no script for this repoint yet and it has never been run**: ask Claude to prepare and test one before you need it. Terraform also still thinks `lifesci-pg` is the database, so do not run `terraform apply` until the state matches.
6. **Check:** run `restore-drill.ps1`-style counts against the result (`-Compare` compares a drill instance only; for a recovered live instance use `scripts\deploy\08-compare-corpus.ps1` and `api.admin --remote stats`), then turn the kill switch off.
7. **Afterwards:** write down what happened, how long it took and what was lost, and delete any temporary instance you made.

If the whole instance was deleted, backups go with it (Cloud SQL deletes automated backups with the instance unless a final backup was kept: **[Confirm]**). The local `backups\*.dump` files and the local database are then the master copy; re-run steps 5 to 10.

## When an alert arrives

One entry per alert. Each alert email names the alert; find it here. Dashboard: Cloud console, Monitoring, Dashboards, "LifeSci agent". Targets: Monitoring, Services, "LifeSci questions" (two SLOs, 28 days; with a few questions a day one bad run moves them a lot, so they are targets to watch, not proof).

| Alert | What it means | Do this first |
|---|---|---|
| LifeSci: server errors (5xx) | More than 5 server errors in 5 minutes from one service | Open the dashboard chart "Server errors (5xx) per service", then `gcloud logging read 'resource.labels.service_name="lifesci-<service>" AND severity>=ERROR' --limit 20`. If it began with a deploy, roll back: `rollback.ps1 -Service <service>` |
| LifeSci: kill switch is on and refusing questions | The kill switch is on (you set it, or it switched on after repeated Claude failures) | `api.admin --remote stats`; when the cause is fixed, `api.admin --remote kill-switch off` |
| LifeSci: a daily cap was reached | A daily spend or question cap stopped questions. This is the limit working | Nothing to repair. Wait for the reset (00:00 UTC), or raise a limit on purpose with `api.admin --remote setting` |
| LifeSci: Model Armor is unavailable | Three or more screening failures in 10 minutes; questions are not released | `gcloud logging read 'jsonPayload.event:"screening unavailable"' --limit 5`; check the Model Armor API and its template |
| LifeSci monthly (Google Cloud only) budget | Google Cloud spend passed 50%, 80% or 100% of the budget. Claude cost is not in it | Billing, Reports; `terraform state list` for a stray resource. Claude spend is in the Anthropic console |
| **LifeSci: 2 or more failed or blocked questions in 1 hour** | Questions ended `failed` or `blocked` more than once in an hour | Dashboard chart "Questions by outcome per hour", then the agent and api logs of that hour for the reason. A failed run is refunded to the visitor, but its Claude cost is kept |
| **LifeSci: 3 or more questions slower than 75 s in 6 hours** | Slow questions in a row. One slow run alone can be an agent cold start (about a minute) and does not alert | Dashboard chart "Response time, slow end (P95)", then the Trace Explorer for the slow runs. Check whether the agent restarted many times (chart "Running instances per service") |
| **LifeSci: the app is down (ui /health fails in 2 of 3 places)** | The public page did not answer `/health` from at least 2 of 3 places. The check exists only while the ui is public, so a paused demo raises no alarm | Open the public address yourself. If it fails, look at the service `lifesci-ui` (a bad deploy: `rollback.ps1 -Service ui`). `/health` calls neither the api nor Claude, so a failure is the ui itself or the network |

**Two things seen on 29 December 2026 when deploying the alerts.** (1) The first `05-deploy.ps1 -Stage 2` failed on one alert with a 404: the new logs-based metric `lifesci_slow_runs` was not visible to Cloud Monitoring yet. Wait a few minutes and run the same command again; it is safe to repeat and it passed. (2) Every plan lists `google_monitoring_dashboard.agent` as a change even when nothing changed: Google adds its own fields (`etag`, `targetAxis`, empty `groupByFields`) to the stored dashboard, so Terraform sees a difference. It is harmless; applying it changes no chart.

## If a check or a question fails

| Symptom | Likely cause | What to do |
|---|---|---|
| Every question says "Something went wrong on our side" | Model Armor unreachable, or Claude refused the call | Look for the alert; `gcloud logging read 'jsonPayload.event:"screening unavailable"' --limit 5`; check the Anthropic key and cap |
| "The demo is paused" | Kill switch on (you, or automatic after repeated Claude failures) | `api.admin --remote stats` then `kill-switch off` once fixed |
| ui loads, questions fail with a Turnstile message | Widget hostname missing, or wrong site key | Add the hostname in Cloudflare; check `turnstile_site_key` and rerun step 9a |
| api healthy, `ready` 503 | Database unreachable or the `api-database-url` secret is empty | Check the database is running; rerun step 9 (`run-job.ps1 -Name migrate`); run `status.ps1` to see which secrets have a value; if the owner password is wrong rerun `03-add-secrets.ps1 -Replace database-url` first |
| mcp or api cannot read its database URL | the secret is empty | Rerun step 9 |
| Agent revision fails "startup probe" checks | Before 2026-12-26: `/healthz` depended on MCP; see step 9a-fix. Now: read the revision log for a crash (missing env var, import error), not for MCP | `gcloud logging read 'resource.labels.service_name="lifesci-agent"' --limit 30`; `/readyz` is the dependency check |
| `lifesci-ingest` fails with `InsufficientPrivilege: permission denied for schema public` (first run, 2026-12-26) | The pipeline tried to run migrations (`CREATE TABLE IF NOT EXISTS public.schema_migrations`) as `lifesci_ingest`, which has no DDL by design. Fixed: the job now runs `ingestion.pipeline --no-migrate`. Nothing had been parsed, embedded or written. | Deploy stage 2 again so the job definition changes (`05-deploy.ps1 -Stage 2`), then rerun `run-job.ps1 -Name ingest`. Read the log: `gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="lifesci-ingest"' --freshness=1d --order=asc` (add `--limit 100`) |
| Ingest log shows `rejections` at stage `embed` with a 403 `PERMISSION_DENIED` | The custom role `lifesciEmbeddingCaller` holds only `aiplatform.endpoints.predict`; Google's docs name it for prompt requests but do not say it covers embeddings, so this is the first real proof. Papers that failed are recorded in `knowledge.rejections`; nothing was charged for them. | Do not guess a permission. Read the error text (it names the missing permission), confirm it in Google's IAM docs, add exactly that one to `embedding_permissions` in `variables.tf`, then `05-deploy.ps1 -Stage 2` and rerun ingest (finished papers are skipped) |
| A question never appears, every panel keeps loading, Status says "Nothing running" (seen 2026-12-26) | Two ui instances were alive at once and the question's join and event stream reached different ones ([ADR 0026](adr/0026-a-lost-question-never-hangs.md)). The page now shows the question at once, ends the wait with a message within 20 s, and a reload shows the answer if the run finished | Reload after a minute. To confirm: `gcloud logging read 'resource.labels.service_name="lifesci-ui" AND jsonPayload.event:"run "' --format="value(timestamp,labels.instanceId,jsonPayload.event)"` shows `run started` on one instance, and the Monitoring metric `run.googleapis.com/container/instance_count` shows two active ui instances. The fix on the Cloud side is session affinity on the ui (`session_affinity` in `infra/terraform/services.tf`): after the next `terraform apply`, check `gcloud run services describe lifesci-ui --region us-central1 --format="value(spec.template.metadata.annotations)"` for `run.googleapis.com/sessionAffinity: 'true'` |
| Cold start is slow (10 to 20 seconds) | Scale to zero | Normal; raise agent minimum instances only if it matters (about $15 a month more per always-on instance) |
| Bill higher than expected | Database size, or a stray resource | Cloud console, Billing, Reports; `terraform state list` shows what Terraform owns |

## What to check every week

Billing reports (expect about $28 to $35), the alert emails, `api.admin --remote link report`, the Anthropic usage page, and that `01-check.ps1` still passes.
