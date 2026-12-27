"""Compare the old baseline search (direct database + embedding) with the MCP route.

Makes no Claude call. Costs a few Vertex embedding calls: one per question for each route.
Needs a running MCP service at MCP_URL (default http://127.0.0.1:8001/mcp; `uv run lifesci-mcp`)
and MCP_TOKEN, MCP_DATABASE_URL and DATABASE_URL in .env. Backlog 28.

Usage: uv run python scripts/compare_baseline_search.py
"""

import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from evals.golden import load_golden
from lifesci_agent.agent_settings import load_agent_settings
from lifesci_agent.baseline import TOP_K
from lifesci_agent.mcp_search import McpSearch
from retrieval.embed import Embedder
from retrieval.migrate import database_url
from retrieval.search import hybrid_search

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden_v1.jsonl"
IDS = (
    "outcome-01",
    "comparison-01",
    "evidence_gap-01",
    "no_answer-01",
    "adversarial-01",
)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    load_dotenv()
    questions = {q.id: q for q in load_golden(GOLDEN)}
    settings = load_agent_settings()
    via_mcp = McpSearch(settings.mcp_url, settings.mcp_token.get_secret_value())
    embedder = Embedder()
    differences = 0
    with psycopg.connect(database_url()) as conn:
        for qid in IDS:
            text = questions[qid].question
            old = hybrid_search(
                conn, text, k=TOP_K, rerank=False, embed=embedder.embed_query
            )
            new = via_mcp(text, TOP_K)
            old_ids = [p.passage_id for p in old]
            new_ids = [p.passage_id for p in new]
            same_ids = old_ids == new_ids
            same_content = [(p.document_id, p.section, p.text) for p in old] == [
                (p.document_id, p.section, p.text) for p in new
            ]
            max_score_gap = max(
                (abs(a.score - b.score) for a, b in zip(old, new, strict=False)),
                default=0.0,
            )
            differences += 0 if same_ids and same_content else 1
            print(
                f"{qid}: old={len(old_ids)} new={len(new_ids)} same ids in same order="
                f"{same_ids} same text={same_content} max score gap={max_score_gap:.2e}"
            )
            if not same_ids:
                print(f"  old: {old_ids}\n  new: {new_ids}")
    print(f"questions with a difference: {differences}")
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
