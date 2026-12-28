# retrieval

Everything that touches the Postgres knowledge base ([ADR 0006](../../docs/adr/0006-knowledge-app-schemas-embedding-1536.md), [ADR 0009](../../docs/adr/0009-migration-runner.md), [ADR 0012](../../docs/adr/0012-hybrid-rrf-default-rerank-off.md)).

- `migrate.py`: the migration runner. It applies the files in `db/migrations` in order and checks a fingerprint of each applied file, so an applied migration must never be edited.
- `search.py`: hybrid search (dense vectors plus BM25, fused with Reciprocal Rank Fusion), filters and synonym expansion.
- `embed.py`: query and passage embeddings (`gemini-embedding-001`, 1536 dimensions). `rerank.py`: the optional ranking call, off by default.
- `store.py`: reads of papers, sections and passages, and citation lookups.
- `provision.py`: creates the database roles' passwords (locally into `.env`, in the cloud into Secret Manager).

## Run the tests

    uv run pytest -q packages/retrieval

The database tests (`test_store.py`, `test_migrate.py`, `test_mcp_role.py`, `test_app_roles.py`) need the local Postgres (`docker compose up -d db`) and are skipped when it is not reachable. They use throwaway databases. Embedding and ranking tests use fakes.
