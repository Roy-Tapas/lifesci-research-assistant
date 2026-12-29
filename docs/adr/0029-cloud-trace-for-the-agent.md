# 0029: Send the live agent's traces to Google Cloud Trace, and add a monitoring dashboard

## Status

Proposed (prepared 2026-12-28 on branch `gcp-tracing`; nothing is deployed until the owner approves `terraform apply`).

## Date

2026-12-28

## Context

The agent's speed was measured on a laptop with Jaeger ([agent trace v1](../results/agent-trace-v1.md)). The speed fixes on branch `agent-speed` are not live. To compare before and after on the real app we need the live agent's traces, and a dashboard that counts questions, time, cost and failures, before the fixes go out. Constraints: the agent's behaviour must not change (prompts, model, effort, hooks, gates, limits); no question, answer, search text, e-mail or account id may reach the trace store; a broken tracing path must never fail or slow an answer; mandatory controls stay in code ([CLAUDE.md](../../CLAUDE.md)); the owner approves every `terraform apply` and deploy.

Checked in Google's current documentation on 2026-12-28:

- The Google-Built OpenTelemetry Collector runs on Cloud Run as a sidecar. Image `us-docker.pkg.dev/cloud-ops-agents-artifacts/google-cloud-opentelemetry-collector/otelcol-google`, version 0.166.0 at the time. Its sample sends gRPC; the Telemetry API page documents OTLP over HTTP with `encoding: proto` to `https://telemetry.googleapis.com`, which is what this ADR uses.
- `roles/telemetry.tracesWriter` ("Cloud Telemetry Traces Writer") exists and holds one permission, `telemetry.traces.write`.
- The smallest CPU for a container is 0.08 vCPU; below 1 vCPU needs concurrency 1 (the agent's value) and memory above 512 MiB needs 0.5 vCPU.
- With request-based billing CPU is only allocated while a request is processed; instance-based billing keeps it for the whole life of the instance (an idle instance is shut down at most 15 minutes after the last request). Instance-based price in us-central1: $0.000018 per vCPU-second and $0.000002 per GiB-second.
- In 0.166.0 two components are named `otlp_http` and `google_client_auth` (the plan used the older names `otlphttp` and `googleclientauth`; the config uses the names the pinned version lists).

Differences found against the plan, and how they were settled: the docs do not list `cloudtrace.googleapis.com` as needed for writing (we enable it anyway, to read traces back with `scripts/trace_report.py --source gcp`); the docs' sample mounts the config as a secret file, while we pass it as an environment variable read with `--config=env:COLLECTOR_CONFIG` (checked locally with the pinned image: `validate` passes).

## Options considered

| Option | Strength | Weakness |
|---|---|---|
| Keep local Jaeger only | Free, already works | Cannot measure the live app |
| Collector sidecar in the agent service (chosen) | Documented Google path; redaction before anything leaves the instance; the agent only talks to 127.0.0.1 | A second container, always-on CPU for the agent |
| Export straight from Claude Code to Google | No sidecar | No place to drop attributes; no allow-list |
| Collector as its own Cloud Run service | No change to the agent's billing | Network hop, a new private service, spans leave the instance unfiltered |

## Decision

1. A variable `agent_tracing` (default `false`) switches on, together: the `otel-collector` sidecar in the agent service only, the OTEL variables, CPU always allocated for the agent (every container of a service must share one billing mode), and the agent's `roles/telemetry.tracesWriter`. The ui, mcp and api services are not changed by it; nothing becomes public.
2. The collector image is pinned by digest. Its config is `infra/terraform/otel/collector.yaml`, passed as `COLLECTOR_CONFIG`. It listens on 127.0.0.1:4318, drops every attribute not on an allow-list (`redaction`, `allow_all_keys: false`), adds `gcp.project_id` after redaction, batches for 200 ms and exports traces only.
3. The agent never gets `OTEL_LOG_TOOL_DETAILS`, `OTEL_LOG_USER_PROMPTS` or `OTEL_LOG_TOOL_CONTENT`. `load_agent_settings` refuses all three on Cloud Run (extending the refusal ADR from the tracing branch), and a test checks that no Terraform file sets them.
4. The api's one `run finished` log line gains `mode`, `latency_ms` (from `started_at` to the final status, measured in the api) and `cost_usd` (the run's total). Four log-based metrics read only the api's line (the ui logs the same words) and the agent's `agent hook denied` lines for the five final-answer reason codes. Labels are only `status`, `mode` and `code`. One dashboard, "LifeSci agent", shows them with Cloud Run's own charts. They are always on, separate from `agent_tracing`. No new alerts and no SLO until real numbers exist after the speed fixes.
5. `scripts/trace_report.py --source gcp` reads Cloud Trace with the owner's own `gcloud` login. Without tool details a subagent has no type, so one that used `search_literature` is called "research" and any other "review".
6. The deploy builds `agent` and `api` only (`04-build-push.ps1 -Only agent,api`); the ui, mcp and ingestion keep the exact digests that are live, so the unrelated ui message refactor does not go out.

## Consequences

### Positive

- The live agent can be measured before the speed fixes, with the same table as on the laptop.
- Nothing about the question or answer leaves the instance: only fixed names, numbers and the run id.
- Off by default; one variable and one `terraform apply` turn it off again.

### Negative

- The agent runs with CPU always allocated while tracing is on. With the agent's 1 vCPU and 2 GiB plus the collector's 0.25 vCPU and 256 MiB, an idle instance costs about $0.024 per 15 minutes at list price (1.25 vCPU x $0.000018 + 2.25 GiB x $0.000002 per second, 900 seconds), before the monthly free tier of 240,000 vCPU-seconds and 450,000 GiB-seconds.
- A hung collector delays the exit of the Claude Code process by about 2 seconds (measured), not the answer.
- Span links are not reached by the redaction processor. Claude Code puts one fixed pair on them (`link.type = parent_of`); the local check tolerates exactly that pair and fails on anything else.
- Log-based metrics count only from the day they exist. P95 on the dashboard is estimated from buckets; exact times come from the database or the traces.
- The "before" is the code of branch `agent-tracing` plus Cloud Trace, not the exact images of release 93ecbf1 (see Evidence).

### Risks

| Risk | Mitigation |
|---|---|
| The sidecar fails to start and the agent never becomes ready | `agent_tracing = false` and one apply, or `rollback.ps1`; the previous revision keeps serving until the new one is ready |
| Spans are lost when an instance is stopped | CPU always allocated; 200 ms batches; step 9 checks that every trace has its root span |
| A future Claude Code version adds a content attribute | The allow-list drops unknown names; `scripts/check_collector_export.py` is rerunnable |
| The Cloud Trace query in `trace_report --source gcp` does not match how Google stores attributes | Tested only on a fixture; the first real run (step 9) is the check |

## Evidence (fill in later)

Checked before deploy (2026-12-28):

- Live images equal the pins of release `r20261227-1309-93ecbf1`. The source files inside the live agent and api images equal commit 93ecbf1 except line endings (CRLF in some files), an empty `deploy/cloudrun` folder, an empty `tests` folder and the design blueprint (private) PDF that `.dockerignore` excludes. So no uncommitted change was built into them.
- The branch differs from 93ecbf1 beyond tracing: the evaluation-only quote-first baseline (refused on Cloud Run, test `test_quote_first_is_refused_on_cloud_run`), a behaviour-neutral `ui/messages.py` rewrite (does not go out: ui is not rebuilt), package metadata and READMEs. `test_baseline_request_unchanged.py` shows the standard baseline sends the same model request as 93ecbf1 (fixture captured by running that commit's code).
- One real local question through the collector with the exporter replaced by `debug`: 31 spans, 22 attribute names, all on the allow-list, none of the question, answer, search words, test account id or any e-mail found (`scripts/check_collector_export.py`; a control needle was found, so the check can fail). Cost $0.1059.
- Broken collector (closed port, hung port): the answer arrives as fast as with a healthy one (`scripts/check_collector_failure.py`, fake Anthropic API, no paid call).
- Plan with `agent_tracing=true`: 8 to add, 1 to change, 0 to destroy.

After the deploy: see `docs/results/gcp-trace-before-v1.md`.

## Revisit when

- Google's collector image or the Telemetry API changes names or endpoints.
- The traces are no longer needed (turn `agent_tracing` off to stop the always-on CPU).
- The speed fixes go live and the dashboard has real numbers: add alerts and an SLO then.
