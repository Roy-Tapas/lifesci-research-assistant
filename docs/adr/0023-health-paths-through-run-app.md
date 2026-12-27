# 0023: Call /health and /ready through run.app, not /healthz and /readyz

## Status

Accepted

## Date

2026-12-26

## Context

`06-smoke-test.ps1` got 404 for `/healthz` on all four services, with and without a token, while `api/readyz` gave 200.

- Cloud Run's known issues ("Reserved URL paths") say `/_ah/` paths and some paths ending in `z` are reserved, and advise avoiding every path that ends in `z`.
- Read-only requests with an identity token: `/healthz` returned a `text/html` 404 with no `Server` header and no trace header, on all four services. `/healthzx` and `/nonexistent-path` came back through `Server: Google Frontend` with JSON bodies (the app's answer, or 401 from mcp's own token check). So the front end answers `/healthz` itself. Cloud Run request logs were too sparse to add proof either way, so the response signature is the evidence **[Confirm]** in the console if needed.
- The 404 comes before IAM, so an anonymous call saw 404 instead of 401/403.
- Startup probes are unaffected: they reach the container directly. ADR 0022 records probes that received the app's own `503 {"status":"tools_unavailable"}` from `/healthz`.

## Options considered

- Accept 404 as a pass without a token: hides the problem and proves nothing. Rejected.
- Script only, using other real paths: works for ui (`/`) and api (`/readyz`), but mcp has no 200 path except its health path, and agent's only one is `/readyz`, also a `z` path. Not enough.
- Add `/health` and `/ready` beside the old paths (chosen).

## Decision

Every service answers `GET /health` (same as `/healthz`); api and agent also answer `GET /ready` (same as `/readyz`). Everything that calls a service through a run.app address (smoke test, `go-public.ps1`, `pause-demo.ps1`, operators) uses the new paths. `/healthz` and `/readyz` stay for compose health checks and Cloud Run startup probes. A 404 is never a pass: without a token a real path gives 401 or 403, with one 200.

## Consequences

### Positive

The smoke test checks real paths. The old paths keep working, so rollback is safe.

### Negative

All four images must be rebuilt and redeployed before the smoke test can pass.

### Risks

Someone calls a `z` path through run.app again. A test fails if a deploy script does.
