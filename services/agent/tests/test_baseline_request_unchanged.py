"""The standard baseline sends the same model request as commit 93ecbf1 (the live release).

The fixture was captured by running ask_model and ask_repair from the 93ecbf1 source with a fake
client. If this test fails, the baseline's request changed: stop and look before deploying.
"""

import json
from pathlib import Path
from typing import Any

from core.tools import Passage
from lifesci_agent import baseline as b

FIXTURE = Path(__file__).parent / "fixtures" / "baseline_request_93ecbf1.json"


class _Messages:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class _Client:
    def __init__(self) -> None:
        self.messages = _Messages()


def test_standard_baseline_requests_equal_the_live_release() -> None:
    passages = [
        Passage(
            passage_id=7,
            document_id="PMC7",
            title="T",
            section="results",
            year=2023,
            text="Weight fell by 10%.",
            score=1.0,
        )
    ]
    client = _Client()
    b.ask_model(client, "claude-sonnet-5-5", "What did semaglutide do?", passages)  # type: ignore[arg-type]
    b.ask_repair(
        client,  # type: ignore[arg-type]
        "claude-sonnet-5-5",
        "What did semaglutide do?",
        passages,
        '{"x":1}',
        ["number_not_in_quote", "x"],
    )
    sent = json.loads(json.dumps(client.messages.calls, sort_keys=True))
    assert sent == json.loads(FIXTURE.read_text(encoding="utf-8"))
