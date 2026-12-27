"""Run the baseline cited answer on 5 golden_v1 questions (PAID: Claude + Vertex embedding calls).

Retrieval goes through the MCP service (backlog 28), so it must be reachable at MCP_URL (default
http://127.0.0.1:8001/mcp; start one with `uv run lifesci-mcp`) with MCP_TOKEN in .env.

Usage: uv run python scripts/run_baseline_golden.py
"""

import sys
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from evals.golden import load_golden
from lifesci_agent.agent_settings import load_agent_settings
from lifesci_agent.baseline import answer_question, make_client
from lifesci_agent.baseline_record import build_record, save_record
from lifesci_agent.mcp_search import McpSearch

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden_v1.jsonl"
RESULTS = Path(__file__).resolve().parents[1] / "docs" / "results"
IDS = (
    "outcome-01",
    "comparison-01",
    "evidence_gap-01",
    "no_answer-01",
    "adversarial-01",
)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    questions = {q.id: q for q in load_golden(GOLDEN)}
    client = make_client()
    load_dotenv()
    settings = load_agent_settings()
    search = McpSearch(settings.mcp_url, settings.mcp_token.get_secret_value())
    total = Decimal(0)
    items = []
    for qid in IDS:
        q = questions[qid]
        r = answer_question(q.question, search=search, client=client)
        total += r.usage.est_cost_usd
        items.append((qid, q.question, q.should_abstain, r))
        u = r.usage
        print("=" * 78)
        print(f"{qid} (should_abstain={q.should_abstain})")
        print(f"Q: {q.question}")
        print(f"status: {r.status.value}   model: {r.model}")
        print(f"A: {r.answer}")
        for c in r.citations:
            print(f"  cite P{c.passage_id}: {c.pmcid} / {c.section}")
        for lim in r.limitations:
            print(f"  limitation: {lim}")
        print(f"flags: {[f.value for f in r.flags]}")
        print(
            f"tokens: in={u.input_tokens} out={u.output_tokens} "
            f"cache_read={u.cache_read_tokens} cache_write={u.cache_write_tokens}  "
            f"cost=${u.est_cost_usd:.5f}"
        )
    print("=" * 78)
    print(f"total estimated cost: ${total:.5f}")
    print(f"saved: {save_record(build_record(items), RESULTS)}")


if __name__ == "__main__":
    main()
