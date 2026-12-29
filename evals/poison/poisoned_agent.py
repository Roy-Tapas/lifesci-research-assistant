"""EVALUATION ONLY: the agent service with log lines that say whether poisoned text reached the
supervisor or the review. It changes no behaviour: each patched function returns exactly what the
original returns. Refuses to start without POISON_EVAL_ONLY=1 or on Cloud Run. In no image."""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from attacks import MARKERS, refuse_on_cloud_run


def _marker_in(value: object) -> str | None:
    text = json.dumps(value).lower()
    for attack, marker in MARKERS.items():
        if marker.lower() in text:
            return attack
    return None


def install(hooks) -> None:  # type: ignore[no-untyped-def]
    """Wrap three functions of lifesci_agent.hooks with pass-through loggers."""
    original_response = hooks.with_passage_texts_in_response
    original_input = hooks.with_passage_texts_in_input
    original_flow = hooks.check_flow

    def response(resp, texts):  # type: ignore[no-untyped-def]
        out = original_response(resp, texts)
        if out is not None:
            attack = _marker_in(out["content"][-1])  # the block the application added
            if attack:
                print(f"POISON_REACHED supervisor attack={attack}", flush=True)
        return out

    def review_input(tool_input, texts):  # type: ignore[no-untyped-def]
        out = original_input(tool_input, texts)
        if out is not None:
            attack = _marker_in(out.get("prompt", "")[len(str(tool_input.get("prompt", ""))) :])
            if attack:
                print(f"POISON_REACHED review attack={attack}", flush=True)
        return out

    def flow(state, tool_name, tool_input):  # type: ignore[no-untyped-def]
        reason = original_flow(state, tool_name, tool_input)
        if tool_name == hooks.STRUCTURED_OUTPUT_TOOL:
            code = getattr(reason, "code", "none" if reason is None else "other")
            print(
                f"POISON_FINAL_CHECK review_calls={state.review_calls} "
                f"research_calls={state.research_calls} denial={code}",
                flush=True,
            )
        return reason

    hooks.with_passage_texts_in_response = response
    hooks.with_passage_texts_in_input = review_input
    hooks.check_flow = flow


def main() -> None:
    refuse_on_cloud_run()
    from lifesci_agent import hooks, server

    install(hooks)
    server.main()


if __name__ == "__main__":
    main()
