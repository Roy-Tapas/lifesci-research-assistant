# lifesci-agent

The agent runtime ([ADR 0015](../../docs/adr/0015-agent-runtime-supervisor-subagents.md)). A small HTTP service (`POST /runs`, streaming newline-delimited events) that the API calls to answer one question. It has two modes:

- **Baseline:** search through the MCP service, one Claude call that writes a cited answer, and one repair call if gate G6 would block the draft. An evaluation-only quote-first variant exists, selected by `AGENT_BASELINE_VARIANT=quote_first` through `compose.eval.yaml`; the service refuses it on Cloud Run.
- **Agentic:** a supervisor with research and review subagents using the Claude Agent SDK, with the five MCP tools and the `evidence-synthesis` skill.

Claude is called through the Anthropic API. The agent holds no database URL and no Google credentials: all retrieval goes through the MCP service. Its output is a draft only. The API decides what is released.

## Main files

- `src/lifesci_agent/server.py`: the HTTP service and its health checks.
- `src/lifesci_agent/baseline.py`, `baseline_events.py`, `baseline_record.py`: baseline mode, its events and the recorded baseline run.
- `src/lifesci_agent/runner.py`, `hooks.py`, `prompts.py`: agentic mode, its guard hooks and prompts.
- `src/lifesci_agent/mcp_search.py`, `mcp_auth.py`: the MCP client and the service-to-service token.
- `skills/evidence-synthesis/SKILL.md`: the skill text the agent loads.

## Run the tests

    uv run pytest -q services/agent

Tests use fakes and make no paid call, except `tests/test_agent_live.py`, which is skipped unless `LIVE_TESTS=1` is set (it calls Claude and spends money).
