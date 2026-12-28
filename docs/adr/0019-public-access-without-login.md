# 0019: Public access without login, with per-visitor, daily and spend limits

## Status

Accepted on 2026-12-26.

The date is the day the app went live on Google Cloud, as the owner states. The repository's records agree: the ADR 0026 incident of 26 December describes a private release that was opened with `gcloud run services proxy`, and the commit of the evening of 26 December (`6315c4c`, "Keep the app public across deploys") assumes a public app. The repository does not hold a log of the go-public step itself.

## Date

2026-12-25

## Context

[ADR 0005](0005-user-identity-propagation.md) assumed invited reviewers signing in at IAP, with 10 questions per user and 100 overall a day. The deployment goal is now different: anyone with the link can use the demo without logging in, recruiters get private links, and the demo must stay affordable and private. Requirements:

- Public visitors: 5 questions per visitor, 10 per network and 25 in total a day, with a hard $5 daily spend cap.
- Recruiter links: one per company, 10 questions a day each, 30 across all links, a separate hard $5 daily cap, a 14-day expiry, revocable and renewable.
- The two budgets never borrow from each other. The most the app can spend is $10 a day. The Anthropic monthly cap stays at $50.
- Only the UI is public. The API, agent and MCP services accept calls only from the service that needs them.
- Visitors cannot see each other's sessions.
- Every number is a setting that can change without a code change.

What exists today: G1 is a local test header refused on Cloud Run; G2, G4, G6, the kill switch and atomic per-user and global quotas are built over Postgres ([ADR 0016](0016-api-gates-execution-and-adapters.md)); G5 and G7 are stubs; runs execute inside the open event-stream request. Measured agentic runs cost $0.08 to $0.23 and take 20 to 65 seconds ([baseline-vs-agent-v1](../results/baseline-vs-agent-v1.md)). The per-run ceiling is $0.50.

Facts about Google Cloud, Cloudflare and legal wording were not all checked; they are marked **[Confirm]**. `pg_textsearch` support on Cloud SQL was checked in Google's documentation on 2026-12-25 (see Database).

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| A. Signed cookie only | Simple; private sessions | Clearing cookies resets the per-visitor limit |
| B. IP-hash only | No cookie | Shared networks (universities, mobile carriers) share one allowance; IPv6 addresses rotate |
| **C. Signed cookie, IP-hash backstop, two pools with global limits and spend caps, Turnstile (chosen)** | The cookie gives the per-visitor limit and session privacy; the IP-hash limits cookie clearing; pool limits and caps are the hard bounds | More parts; Turnstile is a third party |

## Decision

Option C. It replaces decision 1 of [ADR 0005](0005-user-identity-propagation.md) (the IAP signed JWT, its audience, and the promise that Phase 6 replaces the local identity with IAP) and the "signed invite links" revisit item. ADR 0005 decision 2 stays: Cloud Run IAM checks the calling service, a session someone else owns is a 404, and tokens are never logged. It amends [ADR 0002](0002-cloud-run-vs-gke.md) (no load balancer, Cloud Armor or IAP at launch; database and Cloud Run settings), [ADR 0017](0017-gradio-ui-thin-client.md) (the UI identity header and its messages) and G1 and G3 in the [sequence diagrams](../architecture/sequences.md).

### Visitor identity

A random 128-bit id in an HttpOnly, Secure, SameSite=Lax signed cookie, set by the UI service (Gradio mounted in a small FastAPI app, because Gradio alone cannot set cookies). The id is the `user_id` (`v_<id>`); `app.users.email` becomes nullable. The cookie is strictly necessary for abuse control; the legal wording and basis are **[Confirm]** and this is not legal advice.

### UI to API (new G1)

Cloud Run IAM proves the caller is the UI. The UI also sends a signed assertion valid for 60 seconds: visitor id, IP-hash, optional link id, `human_until` and expiry. The API verifies it with a key from Secret Manager. A compromised UI could name any visitor, but it cannot get past the pool limits or spend caps, which live in the API.

### Counting (G3)

One transaction, before the run exists:

1. Read the settings row.
2. Admission check (see "Several visitors at once").
3. Take locks in a fixed order: pool global row, subject row (visitor or link), network row (public pool only), pool spend row.
4. Each count is `INSERT ... ON CONFLICT DO UPDATE ... WHERE n < limit RETURNING`. Spend must satisfy `reserved + spent + reserve <= pool cap`.
5. If any step fails, everything rolls back, so a refused question uses nothing.

The day is UTC. A retry with the same idempotency key reserves nothing, as today. A public question and a link question never touch each other's rows. Limits are checked before a run starts and never halfway through it.

### Spend caps: reserve, then settle

On submission the API reserves the run's maximum (`run_reserve_usd`, $0.50) in `app.spend (pool, day, reserved_usd, spent_usd)`. When the run reaches a terminal status, in the same transaction, it subtracts the reserve and adds the real recorded cost (all attempts, including embedding and ranking). Failed, blocked and abandoned runs settle at the cost recorded so far. A sweep fails runs that were never claimed or were abandoned, and settles them, so reservations cannot leak.

At $0.50 reserved, at most 10 runs per pool are reserved before any settles (at most 3 are in flight at a time). At the measured $0.08 to $0.23 a run, a $5 cap allows roughly 22 to 60 runs, so on the public side the cap often binds before the count of 25. A call already in flight can overshoot, so the real day is the cap plus a small overshoot bounded by the instance maximum (to be measured).

### Fair counting

- A run that ends `failed` from a system error (agent error, timeout, lease lost with no attempts left, screener unavailable, provider refused the call) is refunded from the visitor, network and pool counts in the transaction that marks it failed, guarded by a flag on the run so it happens once. Its cost stays in the spend row. System-error refunds are not capped, because the spend cap bounds the damage.
- A run `blocked` by G6 or G7 is refunded the same way, at most 2 per visitor (or per link) per day. After that the question counts, and the message says so.
- A question flagged by G5 counts. A visitor who leaves mid-run counts.

### Settings without a code change

Stored in `app.controls`: `kill_switch`, `public_visitor_limit` (5), `public_network_limit` (10), `public_daily_limit` (25), `public_cap_usd` (5.00), `links_daily_limit` (30), `links_cap_usd` (5.00), `run_reserve_usd` (0.50), `max_inflight_runs` (3), `max_inflight_public` (2), `refund_blocked_max` (2) and `retention_days` (7). The per-link limit (10) and expiry (14 days) live on the link row. The API reads the settings inside the G3 transaction, so a change applies to the next question with no redeploy. Environment variables only seed the first values.

### Operator commands

Cloud SQL has a private IP, so there is no path from the laptop to the database. Operator commands run as `uv run python -m api.admin ...` on the laptop, which starts an authenticated Cloud Run Job in the VPC with `gcloud run jobs execute`. Commands: change a setting, switch the kill switch, `link create --label`, `link renew`, `link revoke`, and `link report` (questions and cost per label, today and in total). `link create` generates the secret on the laptop, sends only its SHA-256 hash and the label in the job arguments, and prints the link once on the laptop, so the secret never reaches logs or job configuration. Job output holds labels and counts only. Every command is audited. `gcloud run jobs execute --wait` and log retrieval from the laptop are **[Confirm]**.

### Recruiter links

- One link per company: a row in `app.access_links` (id, label, secret hash, daily limit, `expires_at` 14 days after creation, revoked flag, created_at). Renewing extends the expiry; revoking is immediate.
- The link is `https://<ui>/#k=<link_id>.<secret>`. The key is in the URL fragment, which browsers do not send to servers, in Referer headers or to link-preview bots, so it cannot appear in Cloud Run request logs. A few lines of script in the page send the key in a request body to the UI, which checks hash, expiry and revocation, sets a signed cookie that holds the link id only, and the page replaces the address with the clean URL. The UI's access log is configured not to record query strings or bodies, and the logging rules forbid logging URLs. That this works inside the Gradio mount is **[Confirm]**.
- Expiry and revocation are re-checked in the database on every question, so a revoked link stops at once. Anyone holding a link shares its 10 questions a day.
- Link visitors skip Turnstile, do not use the network row, and are not counted toward the public 25.

### When someone clears cookies

They get a new visitor id and a fresh 5. Their old sessions become unreachable and are deleted by the retention job. The 10-per-network cap, the public 25 and the $5 cap limit how far this goes. A determined person using several networks can use the whole public day. That denies service to others and costs at most $5.

### IP addresses

The application never stores or logs the raw IP. The UI computes HMAC-SHA256 with a daily key over the truncated address (/24 for IPv4, /48 for IPv6) and sends only the hash. The API keeps it for 2 days. The daily key stops hashes being linked across days. Cloud Run's own request logs still contain the client IP: set short log retention (suggested 7 days) and an exclusion where possible **[Confirm]**. The client IP is read from the right-most trusted `X-Forwarded-For` entry **[Confirm]**. Truncation merges shared networks, which is why the network cap (10) is above the visitor limit (5).

### Bot abuse

Layers: the network cap, pool limits and caps, a request body size limit, a rate limit on issuing cookies, and Cloudflare Turnstile before the first question (free plan, unlimited challenges, 10 hostnames per widget: [plans](https://developers.cloudflare.com/turnstile/plans/)). Turnstile runs in its least intrusive mode (invisible or non-interactive, **[Confirm]** names). The UI verifies the token on the server with the secret from Secret Manager, does not send the visitor's IP, and fails closed. A pass sets a signed `human_until` (24 hours) tied to the visitor id, and the API rejects a non-link assertion without it. The privacy note says Cloudflare receives the visitor's IP and browser signals to run the check (**[Confirm]** wording). Gradio needs a `head` script and a content security policy that allows Cloudflare (**[Confirm]**). Cloud Armor needs a load balancer and is deferred.

### Several visitors at once

The agent runs at concurrency 1 with at most 3 instances, so at most three runs execute at once. Admission control: before reserving anything, the G3 transaction counts runs that are `queued` or `running` under a live lease, in total and for the public pool. A public question is refused as "busy" when the total has reached `max_inflight_runs` (default 3) or the public count has reached `max_inflight_public` (default 2); a recruiter-link question is refused only when the total has reached `max_inflight_runs`. So public visitors can never fill every slot, and one is always free for recruiter links. A busy reply reserves and counts nothing. Both numbers are settings; the agent's maximum instances is infrastructure, set equal to `max_inflight_runs` (a Terraform variable), so raising one means raising the other. There is no waiting queue, because a queue would hold a lease and a reservation for minutes. At most 55 runs a day are allowed, so collisions are rare and a slot is free a minute later.

Instance limits (our own choices, built as Terraform variables in [ADR 0020](0020-google-cloud-deployment.md); `api` is fixed at 1 at launch): `ui` min 0, max 2, concurrency about 40; `api` min 0, max 2, concurrency about 20; `agent` min 0, max 3, concurrency 1, 1 CPU, 1 to 2 GiB; `mcp` min 0, max 2, concurrency 10. The agent maximum also caps parallel spend.

### Long runs on Cloud Run

- A run executes inside the open event-stream request ([ADR 0016](0016-api-gates-execution-and-adapters.md)), so the instance has CPU while the visitor watches. Request-based billing with CPU throttling is enough, because no run work happens between requests. Code must not rely on threads or background tasks started after a response. The sweep (every 5 minutes) and retention (daily) are Cloud Scheduler calls to an authenticated endpoint.
- **Visitor closes the page:** the stream's request is cancelled and the run stops being driven. Its lease expires after 150 seconds, and the sweep then marks it `failed` and settles the cost recorded so far. The question counts, because the visitor left. Resuming a stream by run id is possible within the lease window but the UI does not do it yet ([ADR 0017](0017-gradio-ui-thin-client.md)); that is later.
- **CPU throttled between requests:** harmless for the reasons above.
- **An instance stops** (new revision, scale-in, crash): Cloud Run sends SIGTERM and allows 10 seconds before SIGKILL ([container contract](https://docs.cloud.google.com/run/docs/container-contract); a longer period is a preview feature, so do not rely on it); the run loses its lease. A reconnecting stream resumes it from the start within 2 attempts. Otherwise the sweep fails it, refunds the count (a system error) and keeps the cost.
- **Settings needed:** request timeout 300 seconds on `ui`, `api` and `agent` (above the 120-second deadline and the 150-second lease; tune against measured runs), startup CPU boost, a `/healthz` startup probe, no session affinity, minimum instances 0 (raise the agent to 1 only if cold starts hurt, at extra cost **[Confirm]**), and `K_SERVICE` left set so the local identity stays refused.

### Session isolation

Gradio state stays per browser session, with no module-level conversation state, and `show_api` is off. Every session and run lookup goes through G2 with the visitor id from the verified assertion. New tests: visitor B gets 404 on A's session, run, event stream and message POST (extends AC-03).

### Service exposure

Only `ui` allows unauthenticated calls. `api`, `agent` and `mcp` require authentication. Invoker bindings: UI service account to `api`, API service account to `agent`, agent service account to `mcp`. The shared MCP token becomes local-only. Internal ingress is not relied on at launch; it can be added later as extra protection (**[Confirm]** how it treats calls between Cloud Run services). Direct VPC egress is set to private ranges only, so traffic to Anthropic goes direct and needs no NAT. Direct VPC egress is billed for network egress only, with no compute charge ([Cloud Run VPC docs](https://docs.cloud.google.com/run/docs/configuring/connecting-vpc)). Internal ingress is still not used (the chain is protected by IAM ID tokens).

### Database

Cloud SQL Enterprise edition, PostgreSQL 17, zonal, smallest tier that holds the corpus and indexes (`db-g1-small` by default; its support for PostgreSQL 17 with both extensions is **[Confirm]** and is tested by the migration job), private IP only, reached through Direct VPC egress, deletion protection on. **Backups:** automated daily backups kept 7 days, point-in-time recovery on (storage cost **[Confirm]**), a maintenance window, and one restore rehearsal into a scratch instance before going public.

`pg_textsearch` is supported on Cloud SQL for PostgreSQL 17 and 18. It is enabled with the database flag `cloudsql.enable_pg_textsearch` (off by default; changing it restarts the instance, so set it at creation) followed by `CREATE EXTENSION pg_textsearch;` ([Google: pg_textsearch](https://docs.cloud.google.com/sql/docs/postgres/pg-textsearch), [flags](https://docs.cloud.google.com/sql/docs/postgres/flags), [extensions](https://docs.cloud.google.com/sql/docs/postgres/extensions)). Google's launch announcement called it a preview; general availability, and whether our `USING bm25 (text)` index in `002_bm25.sql` builds on it, are **[Confirm]**. Test this first on the new instance. If it fails, fall back to built-in Postgres full-text search, re-run the golden retrieval set (paid Vertex calls, so ask first) and show the difference before going public.

### Visitor messages

Plain and polite, with no error codes: what happened, why, and what to do next. A reached shared limit is never presented as the visitor's fault. The page shows, in one small muted-gray line under the question box (13 px, contrast 7:1 on white and 10:1 in the dark theme, above the 4.5:1 minimum): "Please don't enter personal health information. Questions are sent to Anthropic's Claude. About this demo". "About this demo" is a link-style button, closed by default. It opens a short text above the question box (it floats over the chat, so the box and the send button neither move nor are covered): "This is a free personal demo with a daily budget. You can ask {limit} questions a day. Limits reset at {reset time}. A short check by Cloudflare confirms you're a person. A small cookie keeps your questions private to you." Enter or Space opens it, Escape or a click elsewhere closes it, and `aria-expanded` says which. "Questions left today" at the top of the page is the only counter. Link visitors see their link's daily count and no Cloudflare line. N and the reset instant come from `GET /v1/allowance`; the browser shows the time in the visitor's time zone. A small footer links to [GitHub](https://github.com/Roy-Tapas/lifesci-research-intelligence-local) and [LinkedIn](https://www.linkedin.com/in/troy2023), and so do the limit messages. Earlier answers stay on screen: notices are added below the chat and never replace it.

| Situation | Message |
|---|---|
| Visitor limit reached | "You've used your 5 questions for today. This is a free personal demo with a daily budget, so each visitor gets a few questions a day to keep it open for everyone. Your earlier answers are still here. You'll have 5 more after <time>. Meanwhile, you can read about the project on GitHub or LinkedIn." |
| Public daily total or budget reached | "The demo has reached its shared limit for today. It runs on a small daily budget, and it has been well used. This isn't anything you did. Your earlier answers are still here. It opens again after <time>. Meanwhile, you can read about the project on GitHub or LinkedIn." |
| Demo paused | "The demo is paused for now. Tapas has switched it off for maintenance or to protect the budget. Your earlier answers are still here. Please try again later, or see the project on GitHub or LinkedIn." |
| Recruiter link expired, revoked or used up | "This link has expired / has used its questions for today. Links have a time and question limit to keep the demo's cost under control. Please ask Tapas for a new or renewed link, or try the public demo, which has 5 free questions a day. If it is a daily limit, it resets after <time>." |
| All recruiter links' total or budget reached | "The shared limit for all recruiter links has been reached for today. This isn't anything you did. It resets after <time>; the public demo may still have questions left. You can also contact Tapas through LinkedIn." |
| Blocked by the citation checks, refund applied | "I couldn't give you an answer I could back up. Every answer must cite real passages that were retrieved for it, and this one didn't pass those checks, so it wasn't shown. This didn't use up one of your questions. You can rephrase it or ask something narrower." |
| Blocked by the citation checks, refund used up | "I couldn't give you an answer I could back up. Every answer must cite real passages that were retrieved for it, and this one didn't pass those checks, so it wasn't shown. You've already had 2 such answers today, so this question did count toward your 5. You can rephrase it or ask something narrower." |
| Busy | "The demo is busy with other questions right now. Please try again in about a minute. This didn't use up one of your questions." |
| System error | "Something went wrong on our side, so your question wasn't answered. It didn't count toward your 5. Please try again in a moment." |
| Abstained | One of five fixed texts chosen by the abstain code (ADR 0025). Default: "The papers in this collection don't give enough evidence to answer that." |
| Turnstile failed | "We couldn't confirm you're a person. Please reload the page and try again." |
| The page stopped waiting (added by ADR 0026) | "This is taking longer than expected, so the page stopped waiting. Your question may still finish: reload this page in a minute and the answer will be here if it did." |
| The connection to a question was lost (shown by the page's own script, ADR 0026) | "We lost the connection to your question. It may still be running: reload this page in a minute and the answer will be here if it finished." |
| A restored question with no stored answer (ADR 0026) | "I don't have an answer for this question yet. It may still be running. Reload this page in a minute to check." |

### Status panel wording

The Status panel (right side) shows the run's progress. Until 26 December 2026 a question that was refused, or stopped early, left it on "Waiting for the run to start...", which was false. Now:

| Situation | Status shows |
|---|---|
| The question did not start (any refusal before the API accepted it) | `Not started: <reason>.` |
| The API accepted the question, then the connection broke or the wait ran out | The lines of the run so far (stage, tools), then `- Stopped: <reason>` |
| The stream ended without a final event | The lines so far (or `- Stopped: the run ended without an outcome` when there are none) |
| The safety check stopped the question (G5) | `Not started: the safety check stopped the question.` |
| A run that finished | `- Finished: <status>` (unchanged) |

The reasons, one short fixed phrase each, chosen by the API's reason code first and by the failure kind otherwise: `visitor_limit` / `quota_exceeded` "your daily limit is used up"; `network_limit` "the limit for your network is used up"; `pool_limit` / `spend_cap` "the shared daily limit is used up"; `link_limit` "this link's daily limit is used up"; `link_expired` "this link has expired"; `link_revoked` / `link_unavailable` "this link can't be used"; `kill_switch` "the demo is paused"; `busy` "the demo is busy"; `human_check_required` "the person check did not pass"; screening unavailable "the safety check is not available"; validation "the question was not accepted"; conflict "the question clashed with an earlier one"; unauthenticated "this browser could not be identified"; not found "the conversation is no longer available"; network "the server could not be reached"; timeout "no answer arrived in time"; anything else "something went wrong on our side". The page never shows the code itself.

### Worst-case cost

| Bound | Value |
|---|---|
| Public pool | $5 a day, at most 25 questions |
| Recruiter-links pool | $5 a day, at most 30 questions |
| Whole app | $10 a day, plus a small in-flight overshoot |
| A month at both caps | about $300, six times the $50 Anthropic cap |

At the measured agent average of about $0.15 a run, a day with all 55 questions costs about $8, so the caps come close to binding on full days. The $50 Anthropic cap is the real monthly limit, and about 5 full-spend days exhaust it. When it does, Claude calls fail, runs fail as system errors (refunded, no cost), and after a few failures in a row the API engages the kill switch so visitors see the demo-paused message instead of repeated errors. Alerts should warn at 50% and 80% of the Anthropic cap. Google costs outside Claude are in the [deployment order](../phase-6-deployment-order.md). No price in this ADR has been checked.

## Consequences

### Positive

- Anyone can try the demo without an account, and recruiters get revocable per-company links.
- Spend is bounded twice: per day in the API, per month at the provider.
- Counting, refunds and spend settle in one transaction each, so there is no half-charged state.
- Settings change without a deployment, and the kill switch is a database row.
- Link keys stay out of request logs, and no raw IP is stored by the application.

### Negative

- A UI service with cookies, links and Turnstile has to be built, and the API gains a new G1, pools, spend and refund logic and an allowance endpoint.
- A visitor who clears cookies gets a fresh allowance, within the network and pool bounds.
- The $10 a day bound is far above the $50 monthly cap; busy periods will pause the demo.
- Operator commands run as Cloud Run Jobs, not directly against the database.
- Turnstile sends visitor signals to Cloudflare.

### Risks

- **Bot drain of the public pool.** Mitigation: Turnstile, network cap, the cap itself; recruiters are unaffected because their pool is separate.
- **Leaked recruiter link.** Mitigation: revoke at once, 14-day expiry, 10 a day, separate cap.
- **Compromised UI.** It can name any visitor or link, but cannot exceed pool limits or caps.
- **Refund abuse.** Mitigation: at most 2 G6 or G7 refunds a day; system-error refunds are bounded by the spend cap.
- **Reservation leak** if a settle step fails. Mitigation: the sweep and a daily check that reserved spend of finished runs is zero.
- **Cloud Run request logs hold client IPs and may hold URLs.** Mitigation: fragment-based links, short retention, exclusions **[Confirm]**.
- **`pg_textsearch` unavailable or different on Cloud SQL.** Mitigation: test first; the full-text fallback needs a retrieval re-evaluation.
- **Gradio may not support the cookie, redemption script and Turnstile widget cleanly.** Mitigation: prove each in a spike before the public step.

## Implementation notes: G3 (migration 006)

The G3 part is built in the API and the database (`db/migrations/006_budgets.sql`, `PgStore`). What differs from the text above:

- **Locking.** One `SELECT ... FOR UPDATE` on the settings row serializes admissions and reads every limit inside the transaction, instead of locking the pool row first. Settling and refunding take the rows in the same order (subject, network, pool, spend), so they cannot deadlock with it.
- **The sweep refunds a run that never started, and a run that never got a screening verdict.** *Changed by [ADR 0026](0026-a-lost-question-never-hangs.md): a screened run that was never claimed (nobody opened its stream, so no run started) is now refunded, under the same daily cap as blocked answers (`refund_blocked_max`). Before, it counted.* A run whose lease expired and nobody resumed did start: it is failed and settled at its recorded cost, and its question counts. The exception (added with the Model Armor adapter, [ADR 0020](0020-google-cloud-deployment.md)): a run still `queued` and unscreened after `abandon_after_seconds` means gate G5 could not give a verdict, which is a system error, so its question is refunded. A visitor who left and an instance that stopped look the same in the database. The text above says an instance stop is refunded when the sweep finds it; that is not done. A run that `claim` finds out of attempts is a system error and is refunded.
- **Busy.** In flight means `queued` and younger than `abandon_after_seconds` (a new setting, 600), or `running` with a live lease. The default for `max_inflight_public` (2) is a new setting next to `max_inflight_runs` (3).
- **Local use.** The old environment limits became local-only overrides of the stored settings, with a new `API_DAILY_CAP_USD`. Production reads only `app.controls`.
- **Old tables.** `app.usage` and `app.usage_global` are kept, copied into the new tables, and no longer written.
- **Baseline cost.** The query embedding cost reported by the MCP search is added to the baseline run's cost, so the spend cap sees it.
- **Not yet reachable over HTTP:** the link pool and the network count. They are exercised by tests through the store; the visitor identity and link steps will pass them in.

## Implementation notes: visitor identity and recruiter links (migration 007)

Built in `apps/ui` (`web.py`, `identity.py`, `turnstile.py`), `apps/api` (`identity.py`, `admin.py`) and `core.visitor`. What differs from the text above:

- **Local mode.** `UI_LOCAL_MODE` (default on, off Cloud Run) needs no Turnstile and no keys. The UI and API use a public development key, which the API accepts only with `API_LOCAL_IDENTITY=1`. The local UI now sends a signed assertion for a per-browser visitor id, so two local browsers are separate visitors; the old `X-Local-User-*` headers still work against a local API for scripts. Local mode is refused on Cloud Run in both services, and with no `UI_LOCAL_MODE` set on Cloud Run the UI treats itself as production and does not start without its keys.
- **Assertion replay.** Each assertion has a random id and is accepted once. The record is in memory per API instance, so with several instances a captured assertion can be used once on each within 60 seconds. The limits that bound abuse are in the database and are not affected.
- **Cookies.** Three signed cookies: the visitor id (30 days), the human claim (24 hours, tied to the visitor id) and the link (tied to the visitor id, 14 days at most; the link's own expiry is rechecked on every question). A cookie copied to another browser does not work.
- **Redemption.** The UI has no database access, so it asks the API (`POST /v1/links/redeem`). An unknown link and a wrong secret are the same 404. Expired and revoked are reported only when the secret is right. The UI shows no message for a failed redemption yet: the visitor simply stays on the public demo.
- **Network hash.** Keyed per UTC day as in the text. The client address is the socket address, or with `UI_TRUSTED_PROXY_HOPS` n (default 1 in production) the n-th entry from the right of `X-Forwarded-For`. An unreadable address falls into one shared bucket, so a missing address never escapes the network limit. The hash is not stored for link questions. The 2-day retention of `runs.network_hash` is not built yet (it belongs to the retention job).
- **Rate limits** on new cookies (30 an hour) and on redeem and Turnstile attempts (12 a minute) are per network and in memory per UI instance.
- **Logging.** The UI server runs with its access log off and without proxy headers, so no address or URL is logged. A test runs a whole flow and checks that no key, assertion, cookie, link secret, question text or address appears in a log, an audit row or any table.
- **Operator commands** run on the laptop against the local database (`uv run python -m api.admin ...`). The Cloud Run Job wrapper is still to do; the SQL does not change. `link renew` sets the expiry to now plus the days and refuses a revoked link. Every command writes an audit row (`admin_*`).
- **Confirmed in a browser** (the **[Confirm]** items on Gradio): the fragment key is read by a head script, posted in a body and removed from the address inside the Gradio mount; the Turnstile widget (Cloudflare's test key) loads under the content security policy with no violations; Gradio's own cookie and event requests work with the mount. The Gradio handlers are no longer public API endpoints (`api_visibility="private"`) and the footer links are off.
- **Not built yet:** the visitor messages table (the texts are in `ui/messages.py`), Model Armor, and the Cloud Run Job wrapper for the operator commands.

## Implementation notes: what the visitor sees, cleanup and logs (migration 008)

- **Allowance and notice.** `GET /v1/allowance` reports the caller's own count, limit and status, and the next UTC midnight; the UI shows one always-visible line (the counter at the top) and, under the question box, one small line with an "About this demo" button (free personal demo, daily budget, the limit and reset time from the live allowance, Cloudflare for public visitors, one small cookie; no personal health information, Anthropic's Claude). The reset time is a `<time>` tag that the page script rewrites into the visitor's own time zone; the text inside is the UTC fallback.
- **Messages.** Every row of the table above is in `ui/messages.py` with the ADR's words. Additions that are not in the table: a polite message for a link that cannot be used (withdrawn or malformed) that offers the public demo; a message for the shared network limit; one for a G5 block of the question itself; and a closing sentence with the GitHub and LinkedIn links on the link-expired, link-used-up and all-links messages, so both links are repeated in every limit message. A failed run, an unavailable safety check, a network error and any unknown code all show the system-error message, so no code is ever shown. The API's reason code picks the wording; the visitor never sees it.
- **Refund status.** The final event of a blocked run carries `refunded`, so the UI can show the right one of the two citation-check messages.
- **Agentic only outside local mode.** The API refuses `mode: baseline` with 422 `mode_not_available` unless `API_LOCAL_IDENTITY=1`, and the UI hides the choice outside local mode.
- **Maintenance.** `POST /v1/admin/sweep` and `/v1/admin/retention` need `API_ADMIN_TOKEN` as a bearer token (constant-time compare) and answer 404 when it is unset, which is always the case locally and in compose. Retention deletes anonymous (`v_...`) sessions after `retention_days` (7), skips a session that has an unsettled run, removes visitor rows with no sessions left, clears `runs.network_hash` and deletes network usage rows after the new setting `network_hash_days` (2, migration 008). Nothing runs it automatically in local mode; `python -m api.admin sweep|retention` run the same code by hand. Recruiter links and signed-in users (`alice`) are never touched.
- **Logs.** In cloud mode (`K_SERVICE` set) every service writes JSON lines with time, severity, service, logger, event and the run id. The run id travels in `X-Run-Id` from the API to the agent and from the agent to MCP. Our own messages are fixed words; extra fields pass only from an allow-list and only as numbers or short token-like strings; third-party log text (uvicorn, httpx, gradio) is never copied; exceptions keep only their type name; uvicorn and httpx access logs are off. A test runs a whole question and checks that no question, answer, assertion, link key or IP address appears.
- **One API instance at launch.** Replay protection is in memory, so the `api` service is set to max 1 instance. Accepted limit, recorded in `phase-6-deployment-order.md`.


## Implementation notes: the attack test round (26 December 2026)

Results are in [attack-test-results.md](../attack-test-results.md). What changed in the design as built:

- **Held question.** A question sent before the Turnstile check finishes is held by the page: it shows "Checking you're a person…", and sends the question when the check completes. After 25 seconds it says plainly that it ran out of time and leaves the question in the box. If the check fails, the existing failure message stays. The server still checks the human claim on every question; the hold is only for the visitor.
- **Body limits.** The API reads a message body up to 32 KiB and answers 413 `too_large` beyond that (also with no Content-Length). The UI refuses any request body over 512 KiB.
- **Upload routes closed.** Gradio mounts `/gradio_api/upload` whether or not a page has a file input, and it accepted anonymous uploads of any size into the instance's disk. The UI now answers 404 for `/gradio_api/upload*` and `/upload*`.
- **No NUL.** A question or idempotency key holding a NUL character is a 422 (Postgres text cannot hold it; it used to be a 500).
- **Model and passage text is inert.** Answers, limitations, quotes and section names are shown as plain text: links lose their address, images become their alt text, raw tags are escaped, a bare address is shown as code, and the "View paper" link is built only from an http or https address.
- **Correction.** The note above that the Gradio handlers "are no longer public API endpoints" is too strong: `api_visibility="private"` hides them from the generated API page, but `/gradio_api/call/ask` still runs the handler. It is the same call the page makes, with the same cookies, and every control is in the API, so nothing is bypassed.

## Evidence

Status on 2026-12-27, from what the repository can show. A line marked "not shown" means no record of it is in the repository, not that it did not happen.

- Pools, caps, refunds, busy replies and the concurrency cases: done in tests on a throwaway Postgres (`apps/api/tests/test_budgets.py`, `test_visitors.py`, `test_attacks.py`); the attack round is in [attack-test-results](../attack-test-results.md).
- Cross-visitor and link tests: done, same files.
- Deployed smoke test: the smoke test passed on 26 December 2026 (confirmed by the project owner, output not saved in the repo). It is the private check in the runbook (`scripts/deploy/06-smoke-test.ps1`). Smoke tests of each cap are not shown.
- Measured cost per run under the limits: measured locally only (average $0.047 baseline and $0.136 agent over 10 questions, [quote-first-v1](../results/quote-first-v1.md) and [baseline-vs-agent-v1](../results/baseline-vs-agent-v1.md)); not measured on the deployed app.
- A backup restore rehearsal: partly shown. `backups/restore-drill/last-drill.json` records a drill that started 2026-12-27 00:35 UTC, restored a backup into a temporary instance in 338 s and then cleaned the instance up ([ADR 0027](0027-restore-drill.md)). The record has no comparison result (`comparedUtc` is absent and `unexpectedDifferences` is still its starting value, -1), so the repository does not show that the restored data matched the live database.
- Golden retrieval results on Cloud SQL: not shown. [retrieval-v1](../results/retrieval-v1.md) was measured on the local database. The cloud corpus matched the local one on 26 December 2026 (50 papers, 794 passages, same fingerprint, from `scripts/deploy/08-compare-corpus.ps1`): confirmed by the project owner, output not saved in the repo. Golden retrieval was not run on Cloud SQL.

The original list of planned evidence follows.

- Unit and Postgres tests for the pools: concurrent submissions at each limit, rollback of a partial reservation, refunds applied once, G6 refund cap, spend reservation and settlement, and busy replies that change no counter.
- Cross-visitor tests (read, event stream, message POST) and link tests (expired, revoked, used up, key absent from logs).
- Deployed smoke tests: 5th and 6th question, each cap, kill switch, abandoned run settled.
- Measured overshoot, and cost per run under the new limits.
- A backup restore rehearsal.
- Golden retrieval results on Cloud SQL (and for the fallback, if used).

## Revisit when

- Cookie clearing or bot traffic exhausts the public pool in practice.
- The Anthropic cap, or measured costs, change the limits.
- Cold starts or busy replies are common enough to justify a queue or a minimum instance.
- Cloud SQL's `pg_textsearch` status or behaviour changes.
- A login or a load balancer with Cloud Armor is added.
