# 0022: Startup probes check liveness only

## Status

Accepted

## Date

2026-12-26

## Context

`05-deploy.ps1 -Stage 2` created `ui`, `api`, `mcp` and the jobs, then failed on `lifesci-agent` (revision `lifesci-agent-00001-j9b`): "The user-provided container failed the configured startup probe checks", about 60 seconds after the instance started.

Read-only evidence (Cloud Run revision and logs, 2026-12-26):

- The agent listened on port 8080 12.6 s after the instance started (`Uvicorn running on http://0.0.0.0:8080`). Port, CPU (1), memory (2 GiB) and environment were as configured.
- All 12 probes got `503 {"status":"tools_unavailable"}`; the app logged `healthz: kb tools not listed: HTTPStatusError` each time.
- The agent's `/healthz` called MCP (`tools/list` with an ID token). `lifesci-mcp` had an **empty IAM policy**: the `agent -> mcp` invoker binding (`google_cloud_run_v2_service_iam_member.invokers`) is created only after the services exist, and Terraform stopped at the agent's failure, so MCP answered 403.

So the probe asked "is MCP reachable and does IAM allow me?", which is false on any first deployment. The probe window (60 s) was not the problem: the process was up after 12.6 s.

## Options considered

- Remove the startup probe. Cloud Run would then treat any listening port as started; a hung process would go unnoticed. Rejected.
- Raise the failure threshold. Would only delay the same failure. Rejected.
- Create the invoker binding before the agent. Possible, but it keeps a startup probe that depends on another service's IAM, network and database; a later MCP outage would stop every new agent instance from starting.
- Make `/healthz` liveness only and move the dependency check to `/readyz` (chosen).

## Decision

A startup probe proves only that the process itself is serving. The agent's `/healthz` returns `{"status":"ok"}` and calls nothing. The old MCP tool-list check is now `/readyz` (200 `ready` or 503 `tools_unavailable`), called by `06-smoke-test.ps1`, never by Cloud Run. Same rule for the others: `ui`, `mcp` and `api` `/healthz` are static. The API no longer waits for the database when it opens its pool (`pool.open(wait=False)`): with an unreachable database the old code never listened (psycopg's 30 s pool timeout, then exit), so the startup probe failed; `/readyz` reports the database.

## Consequences

### Positive

A first deployment, an MCP outage or a database restart cannot fail a new instance's startup. Readiness is still checked, by the smoke test and by `/readyz`.

### Negative

A running agent that cannot reach MCP now reports healthy on `/healthz`; the run then fails with a clear error event instead. Alerts on 5xx cover it.

### Risks

Someone points a probe at `/readyz` again. A test (`deploy/tests/test_cloud_files.py`) fails if `services.tf` mentions `/readyz` or the agent's `/healthz` calls MCP or loads settings.

## Evidence (fill in later)

Local replay with Cloud Run's limits (`deploy/cloud-check/startup_probe.py`, 1 CPU, 2 GiB, `PORT=8080`, MCP answering 403): the deployed image (`sha256:3eb30905...`) fails all 12 probes in 56 s with the same 503 body; the fixed image answers 200 after 5.7 s locally. Cloud Run cold start of the old image to listening: agent 12.6 s, api 3.5 s, mcp 4.0 s to listening, and ui 10.2 s to its first passing probe, against a 60 s window. API with an unreachable database: old image never answers `/healthz`; fixed image answers 200.

## Revisit when

A service needs a slow warm-up (add a `startup_probe` initial delay, not a dependency check), or the startup time measured on Cloud Run exceeds half of the 60 s window.
