"""Baseline cited answer: hybrid search (rerank off) through MCP, then one Claude call (ADR 0008).

The model SDK lives here, not in ``core``. Retrieved text is untrusted data: it is placed in the
user turn only, and every citation the model returns is checked in application code.
"""

import logging
import os
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

from anthropic import Anthropic
from core.baseline import (
    BaselineDraft,
    BaselineFlag,
    BaselineStyle,
    format_evidence,
    parse_draft,
    repair_text_for,
    schema_for,
    system_prompt_for,
    validate_baseline,
)
from core.contracts import (
    CitablePassage,
    Contract,
    DraftResult,
    RunStatus,
)
from core.gates import (
    INSUFFICIENT_EVIDENCE_MESSAGE,
    check_citations,
    g6_diagnosis,
)
from core.tools import Passage
from dotenv import load_dotenv
from pydantic import Field, HttpUrl, ValidationError

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-5"
TOP_K = 10
MAX_TOKENS = 2000
PER_MTOK = Decimal(1_000_000)

# search(question, k): the top k passages, in ranked order. Production: lifesci_agent.mcp_search.
Search = Callable[[str, int], list[Passage]]


class Pricing(Contract):
    """USD per million tokens. Defaults are the Sonnet 5.5 list prices (checked 2026-12-20 via
    the claude-api skill, cached 2026-11-03). Cache write is the 5-minute rate, 1.25x input."""

    input: Decimal = Decimal("2.00")
    output: Decimal = Decimal("10.00")
    cache_read: Decimal = Decimal("0.10")
    cache_write: Decimal = Decimal("2.50")


class Usage(Contract):
    input_tokens: int = Field(default=0, ge=0)  # uncached input only
    output_tokens: int = Field(default=0, ge=0)  # includes thinking tokens
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    est_cost_usd: Decimal = Decimal(0)

    def plus(self, other: "Usage") -> "Usage":
        """The sum of two calls, with the cost of both."""
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            est_cost_usd=self.est_cost_usd + other.est_cost_usd,
        )

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


def estimate_cost(usage: Usage, pricing: Pricing | None = None) -> Decimal:
    """Estimated USD for one call."""
    p = pricing or Pricing()
    return (
        usage.input_tokens * p.input
        + usage.output_tokens * p.output
        + usage.cache_read_tokens * p.cache_read
        + usage.cache_write_tokens * p.cache_write
    ) / PER_MTOK


class CitedPassage(Contract):
    passage_id: int
    pmcid: str
    section: str


class BaselineResult(Contract):
    status: RunStatus
    answer: str | None = None
    citations: list[CitedPassage] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    flags: list[BaselineFlag] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    model: str


def model_name() -> str:
    """CLAUDE_MODEL from the environment, else the default."""
    return os.environ.get("CLAUDE_MODEL") or DEFAULT_MODEL


def make_client() -> Anthropic:
    """An Anthropic API client. ANTHROPIC_API_KEY comes from .env or the environment."""
    load_dotenv()
    return Anthropic()


def usage_from(response: Any, pricing: Pricing | None = None) -> Usage:
    raw = response.usage
    usage = Usage(
        input_tokens=raw.input_tokens or 0,
        output_tokens=raw.output_tokens or 0,
        cache_read_tokens=getattr(raw, "cache_read_input_tokens", 0) or 0,
        cache_write_tokens=getattr(raw, "cache_creation_input_tokens", 0) or 0,
    )
    return usage.model_copy(update={"est_cost_usd": estimate_cost(usage, pricing)})


def _text(response: Any) -> str | None:
    for block in response.content:
        if block.type == "text":
            return str(block.text)
    return None


def _failed(
    model: str, flag: BaselineFlag, usage: Usage | None = None
) -> BaselineResult:
    return BaselineResult(
        status=RunStatus.FAILED, flags=[flag], usage=usage or Usage(), model=model
    )


def ask_model(
    client: Anthropic,
    model: str,
    question: str,
    passages: Sequence[Passage],
    style: BaselineStyle = BaselineStyle.STANDARD,
) -> Any:
    """The single Claude call. No thinking or sampling parameters: Sonnet 5.5 rejects them."""
    return client.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": system_prompt_for(style),
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": format_evidence(question, passages)}],
        output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": schema_for(style)},
        },
    )


def ask_repair(
    client: Anthropic,
    model: str,
    question: str,
    passages: Sequence[Passage],
    first_text: str,
    codes: Sequence[str],
    style: BaselineStyle = BaselineStyle.STANDARD,
) -> Any:
    """The one follow-up call: the same turns as the first call, the first draft as the model's
    own turn, then the reason codes. The draft goes to the model only and is never logged."""
    return client.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": system_prompt_for(style),
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[
            {"role": "user", "content": format_evidence(question, passages)},
            {"role": "assistant", "content": first_text},
            {"role": "user", "content": repair_text_for(style, codes)},
        ],
        output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": schema_for(style)},
        },
    )


def citable_from(passages: Sequence[Passage]) -> dict[int, CitablePassage]:
    """The retrieved passages as gate G6 sees them. The URL is not used by the check."""
    return {
        p.passage_id: CitablePassage(
            passage_id=p.passage_id,
            document_id=p.document_id,
            section=p.section,
            source_url=HttpUrl(
                f"https://www.ebi.ac.uk/europepmc/webservices/rest/{p.document_id}/fullTextXML"
            ),
            text=p.text,
        )
        for p in passages
    }


def g6_codes(draft: BaselineDraft, passages: Sequence[Passage]) -> list[str]:
    """Reason codes if gate G6 would block this draft, else an empty list."""
    as_result = DraftResult(
        answer=draft.answer, citations=draft.citations, limitations=draft.limitations
    )
    sources = citable_from(passages)
    if check_citations(as_result, sources).status is not RunStatus.BLOCKED:
        return []
    return g6_diagnosis(as_result, sources) or ["g6_blocked"]


class BaselineDrafted(Contract):
    """The model's raw draft, the passages it was shown and the cost. Nothing is validated."""

    passages: list[Passage]
    draft: BaselineDraft | None = None
    failure: BaselineFlag | None = None
    usage: Usage = Field(default_factory=Usage)
    model: str
    repair_codes: list[str] = Field(
        default_factory=list
    )  # G6 reasons that caused a retry
    repaired: bool = False  # True if the follow-up call was made
    # What the search cost (the query embedding, reported by the MCP service). Not in ``usage``,
    # which is Claude's. The run's recorded cost is the sum, so the spend cap sees both.
    retrieval_cost_usd: Decimal = Decimal(0)


def draft_answer(
    question: str,
    *,
    search: Search,
    client: Anthropic | None = None,
    model: str | None = None,
    pricing: Pricing | None = None,
    repair: bool = False,
    style: BaselineStyle = BaselineStyle.STANDARD,
) -> BaselineDrafted:
    """Retrieve the top 10 passages (no rerank) and ask Claude once. Validates nothing.

    With ``repair``, a draft that gate G6 would block gets one follow-up call that carries the
    reason codes and passage ids. The second draft replaces the first if it parses, and both calls
    are counted in the usage. The API still runs G6 on whatever is returned.

    ``style`` picks the prompt and the reply layout of the one Claude call (and of the retry). The
    default is the standard baseline; ``QUOTE_FIRST`` is the evaluation-only variant. The search,
    the repair rule and everything after the call are identical.
    """
    chosen = model or model_name()
    passages = search(question, TOP_K)
    retrieval_cost = Decimal(getattr(passages, "est_cost_usd", 0))
    if not passages:
        return BaselineDrafted(
            passages=[],
            failure=BaselineFlag.NO_PASSAGES,
            model=chosen,
            retrieval_cost_usd=retrieval_cost,
        )

    response = ask_model(client or make_client(), chosen, question, passages, style)
    usage = usage_from(response, pricing)
    failure: BaselineFlag | None = None
    draft: BaselineDraft | None = None
    if response.stop_reason == "refusal":
        failure = BaselineFlag.MODEL_REFUSED
    elif response.stop_reason == "max_tokens":
        failure = BaselineFlag.TRUNCATED
    else:
        try:
            draft = parse_draft(_text(response) or "", style)
        except ValidationError:
            failure = BaselineFlag.UNPARSEABLE
    codes: list[str] = []
    repaired = False
    if repair and draft is not None:
        codes = g6_codes(draft, passages)
    if codes:
        log.info("baseline repair retry after G6 reasons: %s", codes)
        second = ask_repair(
            client or make_client(),
            chosen,
            question,
            passages,
            _text(response) or "",
            codes,
            style,
        )
        usage = usage.plus(usage_from(second, pricing))
        repaired = True
        if second.stop_reason not in ("refusal", "max_tokens"):
            try:
                draft = parse_draft(_text(second) or "", style)
            except ValidationError:
                pass  # keep the first draft: G6 will block it, and the cost is counted
    return BaselineDrafted(
        passages=list(passages),
        draft=draft,
        failure=failure,
        usage=usage,
        model=chosen,
        repair_codes=codes,
        repaired=repaired,
        retrieval_cost_usd=retrieval_cost,
    )


def answer_question(
    question: str,
    *,
    search: Search,
    client: Anthropic | None = None,
    model: str | None = None,
    pricing: Pricing | None = None,
) -> BaselineResult:
    """Retrieve, ask Claude once, validate the citations."""
    drafted = draft_answer(
        question, search=search, client=client, model=model, pricing=pricing
    )
    chosen = drafted.model
    if drafted.failure is BaselineFlag.NO_PASSAGES:
        return BaselineResult(
            status=RunStatus.ABSTAINED,
            answer=INSUFFICIENT_EVIDENCE_MESSAGE,
            flags=[BaselineFlag.NO_PASSAGES],
            model=chosen,
        )
    if drafted.draft is None:
        assert drafted.failure is not None
        return _failed(chosen, drafted.failure, drafted.usage)
    draft = drafted.draft

    supplied = {p.passage_id for p in drafted.passages}
    cited = {c.passage_id for c in draft.citations}
    # A passage the search returned exists by construction, so no database lookup is needed: the
    # provenance comes from the passages themselves.
    found = {
        p.passage_id: (p.document_id, p.section)
        for p in drafted.passages
        if p.passage_id in cited
    }
    decision = validate_baseline(draft, supplied, set(found))
    return BaselineResult(
        status=decision.status,
        answer=decision.answer,
        citations=[
            CitedPassage(passage_id=pid, pmcid=found[pid][0], section=found[pid][1])
            for pid in decision.citations
        ],
        limitations=decision.limitations,
        flags=decision.flags,
        usage=drafted.usage,
        model=chosen,
    )
