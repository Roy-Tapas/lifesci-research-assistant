# api

The FastAPI service between the Gradio page and the agent runtime ([ADR 0016](../../docs/adr/0016-api-gates-execution-and-adapters.md), [ADR 0019](../../docs/adr/0019-public-access-without-login.md)). It is where the mandatory controls live, in code: it verifies the signed visitor assertion (G1), checks that a session belongs to its caller (G2), applies the kill switch, daily limits and spend caps (G3), validates the question (G4), screens the question and the answer with Model Armor (G5, G7) and validates every citation against the database (G6). Only the API builds the final, user-facing result. The UI never reaches the database or the model.

## Main files

- `src/api/app.py`: the routes (`/v1/sessions`, `/v1/sessions/{id}/messages`, `/v1/runs/{id}/events` as a server-sent stream, `/v1/allowance`, `/v1/links/redeem`, health and readiness) and the request size limit.
- `src/api/service.py`: the run flow: ownership, quota and run creation in one transaction, execution under a lease, G5 to G7 and settling the cost.
- `src/api/identity.py`: visitor assertion and local-identity checks. `src/api/settings.py`: settings from the environment.
- `src/api/adapters/`: `postgres.py` (sessions, runs, quotas, audit), `model_armor.py` and `screener.py` (screening), `agent_http.py` (the call to the agent service).
- `src/api/admin.py`: operator commands (`stats`, `sweep`, `retention`, links, kill switch), run locally or as a Cloud Run job with `--remote`.

The route list is in [docs/api.md](../../docs/api.md).

## Run the tests

From the repository root:

    uv run pytest -q apps/api

Many tests create a throwaway database inside the local Postgres of the Compose stack (`docker compose up -d db`). If it is not reachable they are skipped, not failed, so check the summary line for skips. No test makes a paid call: the agent is a scriptable fake and screening is a local stand-in.
