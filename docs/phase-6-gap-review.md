# Phase 6 gap review: what must change before Cloud Run

Review of 25 December 2026 against the code and documents in the repository. Status column updated the same day after the cloud side was built: **no cloud resources or paid calls were created** at that time. *Update 27 December 2026: the resources were then created and the app has been live since 26 December; the "Status today" column below is as of 25 December and was not updated again.* The public-access design is in [ADR 0019](adr/0019-public-access-without-login.md); the order of work is in [phase-6-deployment-order.md](phase-6-deployment-order.md).

Status: **Built** (real code, tested locally), **Stand-in** (local substitute), **Not built**. Timing: **Before going public** or **Later**. Sources: [threat model](threat-model.md), [sequence diagrams](architecture/sequences.md), [backlog](backlog-phase2-review.md), ADRs [0005](adr/0005-user-identity-propagation.md), [0014](adr/0014-mcp-readonly-role-and-transport.md), [0016](adr/0016-api-gates-execution-and-adapters.md), [0017](adr/0017-gradio-ui-thin-client.md) and [0018](adr/0018-container-layout-and-local-credentials.md).

| Item | Status today | Must change for Cloud Run | Timing |
|---|---|---|---|
| G1 identity | Stand-in: `X-Local-User-Sub`, only with `API_LOCAL_IDENTITY=1`, refused when `K_SERVICE` is set. IAP check not built | Signed visitor assertion from the UI (ADR 0019) | Before going public |
| G2 ownership | Built, keyed on `user_id` | `user_id` becomes the visitor id; add cross-visitor tests for read, event stream and message POST | Before going public |
| G3 quotas | Built, atomic, 10 per user and 100 overall, read from env at start-up | Two pools, a settings table, network and link counts, refunds | Before going public |
| G3 spend caps | Not built | Reserve the per-run maximum, settle to the real cost; one $5 cap per pool | Before going public |
| G3 kill switch | Built: one row in `app.controls`, checked at submission and at claim | Operator command, a deployed test, automatic engage when the provider refuses calls | Before going public |
| G3 admission (busy) | Not built | In-flight limit of 3 and at most 2 public (settings `max_inflight_runs`, `max_inflight_public`), so one slot is always free for recruiter links; agent max instances 3; a "busy" reply uses no question | Before going public |
| G4 input limit | Built (2,000 characters) | Keep; add a body size limit at the UI edge | Before going public |
| G5 and G7 screening | **Built** (2026-12-25): `ModelArmorScreener` behind the port, fails closed, cloud mode refuses to start without a template; the local stand-in stays for local runs. Not yet run against the real service | Deploy the template (Terraform), run `scripts/run_screening_live.py` (18 fixed attacks and GLP-1 questions), then re-run the G6 adversarial set. Price checked: free to 2 million tokens a month, then $0.10 per million ([SCC pricing](https://cloud.google.com/security-command-center/pricing)); no cost expected | Before going public |
| G6 citations | Built, tested against Postgres | No structural change; re-run the adversarial set once Model Armor is live | Before going public (re-test) |
| Per-run ceiling | Built ($0.50, 500k tokens, 8 turns, 120 s) | Make it a setting; it is also the reserved amount | Before going public |
| Anthropic monthly cap | Not set | $50 with auto-reload off; $10 a day of caps is six times it, so alerts at 50% and 80% | Before going public |
| Google credentials mount | **Built** in Terraform: one service account per service and per job, no keys (the organization forbids them), no mount in the cloud | Apply and verify with the smoke test | Before going public |
| Baseline mode's direct database access (backlog 28) | **Built** (2026-12-25): baseline search goes through the MCP `search_literature` tool; the agent has no database URL, database code or ADC mount (tests check it) | Nothing further for the agent; deployed service accounts are still to be built | Done in code; verify when deployed |
| Secrets | **Built** in Terraform and scripts: seven empty secrets, per-secret access, a script that adds values without showing them; the MCP role password is generated inside the migration job | Run steps 5 to 9 of the [runbook](deploy-runbook.md) | Before going public |
| MCP, agent and API access | **Built**: ID tokens from the metadata server on ui to api, api to agent and agent to mcp (`cloudauth`); invoker bindings only along that chain; the MCP token stays as a second check | Verify on the deployed services (smoke test: anonymous calls get 403) | Before going public |
| Conversation memory | Built: history from `app.messages` (succeeded and abstained runs), so it lives in Postgres, not on an instance. `app.summaries` use not checked | 7-day retention job for anonymous sessions and a notice; check `app.summaries` | Before going public (retention); Later (summaries) |
| Logging | **Built**: structured logs (earlier); Terraform sets 7-day `_Default` retention and drops non-5xx request logs (they hold client IPs) | Apply. Whether a `starts_with` alert filter and the exclusion filter are accepted is checked at the first apply | Before going public |
| Audit | Built table | Store visitor-id prefix and IP-hash only | Before going public |
| Limits panel and visitor messages | Partly: fixed messages per error code (ADR 0017) | `GET /v1/allowance`, the messages in ADR 0019, earlier answers kept on screen | Before going public |
| Turnstile | Not built | Widget, server verification, signed human claim | Before going public |
| Operator commands | **Built**: `python -m api.admin --remote ...` starts the `lifesci-admin` Cloud Run Job; link secrets are made on the laptop and only the hash is sent; `stats` command added | Deploy and try each command (runbook) | Before going public |
| Database | **Built** in Terraform: Cloud SQL Enterprise, PostgreSQL 17, zonal, private IP only, SSL required, `pg_textsearch` flag, daily backups kept 7, PITR, deletion protection, disk growth capped; `db-g1-small` by default. Not created | Create, run the migration job, run one hybrid query, rehearse one restore. Tier support for PostgreSQL 17 with both extensions is **[Confirm]** | Before going public |
| Alerts | **Built** in Terraform: 5xx, kill switch, caps, Model Armor unavailable, budget (optional); logs record refusals by code. Anthropic spend is set in the Anthropic console, not here | Apply; set the Anthropic cap and emails first | Before going public |
| Screening of history, summaries and retrieved text (backlog 22) | Open | Decide from injection results | Later |
| Abstention rule (26) and router (27) | Open | Quality and cost levers for agentic mode | Later |
| Resume an interrupted stream | Not built (ADR 0017) | Resume by run id within the lease window | Later |
| VPC Service Controls, CMEK, Cloud Armor, load balancer, Cloud Deploy, Binary Authorization | Not built | Not needed for a small public demo | Later |

## Notes

- Nothing here has been run on Google Cloud. Prices were checked on 2026-12-25 and are linked in the [runbook](deploy-runbook.md#what-it-costs); platform behaviour that could not be settled is still marked **[Confirm]**.
- Cloud SQL `pg_textsearch` support was checked in Google's documentation (PostgreSQL 17 and 18, flag `cloudsql.enable_pg_textsearch`). Google's page states no preview or general-availability label for it; index compatibility and the minimum memory remain **[Confirm]** and are tested by the migration job before anything is public ([pg_textsearch docs](https://docs.cloud.google.com/sql/docs/postgres/pg-textsearch)).
- The threat-model controls for cost runaway and stolen credentials stay "not implemented" until the items above land.
