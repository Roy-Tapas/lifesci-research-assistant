# Reading guide

Where to start, depending on what you want to know. Every link points to a file in this repository.

## In 5 minutes

1. The [README](../../README.md): what the app is, the main numbers, and what is **not** proven.
2. The [disclaimer](../../DISCLAIMER.md): research use only, not medical advice.
3. The [acceptance criteria](../acceptance-criteria.md): each target, with its honest status (met, partly met, not met).

## How it is built and why

- [Product brief](../product-brief.md) and [architecture](../architecture/c4.md), with the [run sequences](../architecture/sequences.md) and the gates G1 to G7.
- [Threat model](../threat-model.md), [attack test plan](../attack-test-plan.md) and [results](../attack-test-results.md).
- Decisions are in [docs/adr](../adr/). Good first reads: [Agent SDK vs LangGraph](../adr/0001-claude-agent-sdk-vs-langgraph.md), [agent runtime](../adr/0015-agent-runtime-supervisor-subagents.md), [API gates](../adr/0016-api-gates-execution-and-adapters.md), [public access and limits](../adr/0019-public-access-without-login.md), [passage text for the supervisor](../adr/0028-passage-text-for-the-supervisor.md) and [Cloud Trace for the agent](../adr/0029-cloud-trace-for-the-agent.md).

## What was measured

- Retrieval: [retrieval-v1](../results/retrieval-v1.md).
- Baseline against agent, then on 30 fresh questions: [baseline vs agent](../results/baseline-vs-agent-v1.md), [quote-first](../results/quote-first-v1.md), [fresh questions](../results/fresh-questions-v1.md).
- Speed work: [agent speed](../results/agent-speed-v1.md), and where the time goes: [agent trace](../results/agent-trace-v1.md).
- On Google Cloud: [before](../results/gcp-trace-before-v1.md) and [after](../results/gcp-trace-after-v1.md) the speed work (8 questions each).
- Hidden instructions in a paper: [poisoned-paper test](../results/poisoned-passage-v1.md).

All of these are small samples. Each page says what it cannot show.

## Running it

- On your computer with Docker: the [Quick start](../../README.md#quick-start).
- On Google Cloud: the [deploy runbook](../deploy-runbook.md), including [when an alert arrives](../deploy-runbook.md#when-an-alert-arrives), and the [Terraform](../../infra/terraform).
