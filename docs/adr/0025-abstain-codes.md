# 0025: The agent abstains with a code, and the server writes the message

## Status

Accepted

## Date

2026-12-26

## Context

Every abstention showed "The papers in this collection don't give enough evidence to answer that", even when that was not the reason: a request for a personal dose, an off-topic question, a request for the agent's instructions, and a study that is not in the collection all got it. A visitor was told the evidence was thin when the real reason was something else.

Constraints: the model's words must never reach the visitor on an abstention (they would skip gate G7, which only screens answers that have citations), and mandatory controls live in application code (CLAUDE.md). The owner approved this change of behaviour.

## Options considered

- Show the model's own explanation: clearer wording, but unscreened model text reaches the visitor. Rejected.
- Classify the question in application code (keywords or a second model call): adds a second source of truth for when to abstain, and a cost. Rejected.
- The agent returns a code from a fixed list; the server maps it to fixed text (chosen).

## Decision

`DraftResult.abstain_code` carries one of `personal_medical`, `off_topic`, `not_found`, `instructions`, `not_enough_evidence`. `check_citations` (G6) abstains as before when a draft has no citations, and now takes the answer text from `ABSTAIN_MESSAGES` for the code. The field is a bounded string, not an enum, so an unknown value never fails the run: it maps to `not_enough_evidence`, as does a missing code and a draft that loses its citations at the check. A code on a draft with citations is ignored. The supervisor prompt describes the codes; the prompt guides the choice, but the text is fixed in code. The UI shows the API's abstained `answer` only if it is exactly one of the five texts.

When the agent abstains, which citation checks apply, and the safety-check message are unchanged. The baseline mode never sets a code.

## Consequences

### Positive

Visitors see the real reason. No model-written text is shown on an abstention. Unit tests cover every code, an unknown code and a missing code (`packages/core/tests/test_gates.py`, `apps/api/tests/test_runs.py`, `apps/ui/tests/test_ui.py`).

### Negative

The model can pick the wrong code (for example `off_topic` for an on-topic question). The effect is a wrong sentence on a question that was going to abstain anyway; it cannot make an unsupported answer appear.

### Risks

The codes depend on the model following the prompt. Mitigation: any wrong, missing or invented code falls back to `not_enough_evidence`, and the code is logged so a pattern can be seen.

## Evidence (fill in later)

Five live questions, one per code, on the local app (see the report for this change).

## Revisit when

Logs show a code chosen wrongly often, or a sixth reason is needed.
