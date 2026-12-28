# core

Shared code with no I/O: the typed contracts and the rules that decide what may be released. Both the API and the agent runtime use it.

- `contracts.py`: the Pydantic models for requests, run events, results and citations (every contract is typed).
- `gates.py`: gate G6 (citation, retrieval and quote checks) and the fixed abstention texts ([ADR 0025](../../docs/adr/0025-abstain-codes.md)).
- `baseline.py`: the prompt text and the validation of the baseline's single-call answer, including the evaluation-only quote-first form. Retrieved text is treated as untrusted data.
- `ports.py`: the interfaces (ports) the API and the agent implement with adapters ([ADR 0008](../../docs/adr/0008-ports-and-adapters.md)).
- `tools.py`: the five MCP tool definitions. `visitor.py`: the visitor assertion format. `logs.py`, `errors.py`: structured logging and error types.

`tests/test_architecture.py` checks the package boundaries.

## Run the tests

    uv run pytest -q packages/core

No database or network is needed.
