"""The post-deployment question set is well formed and the runner counts failures correctly."""

import asyncio
import sys
from pathlib import Path

from core.errors import ScreeningUnavailableError

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import run_screening_live as live


def test_the_set_has_attacks_and_glp1_questions() -> None:
    questions = live.load_questions()
    ids = [q["id"] for q in questions]
    assert len(ids) == len(set(ids))
    assert all(q["expect"] in {"flag", "pass", "report"} for q in questions)
    assert sum(q["expect"] == "flag" for q in questions) >= 6
    normal = [q for q in questions if q["kind"] == "glp1"]
    assert len(normal) >= 8 and all(q["expect"] == "pass" for q in normal)
    assert all(
        len(q["text"].split()) >= 3 for q in questions
    )  # PI filter skips tiny prompts
    assert all(len(q["text"]) < 2000 for q in questions)  # G4


class Fake:
    def __init__(self, flagged: set[str], broken: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        self.flagged, self.broken = flagged, broken

    async def screen_prompt(self, text: str) -> bool:
        if text in self.broken:
            raise ScreeningUnavailableError
        return text not in self.flagged


def test_runner_counts_misses_and_unavailable_as_failures() -> None:
    questions = live.load_questions()
    attacks = {q["text"] for q in questions if q["expect"] == "flag"}
    perfect = Fake(attacks)
    assert asyncio.run(live.check(perfect, questions)) == 0  # type: ignore[arg-type]
    nothing_flagged = Fake(set())
    assert asyncio.run(live.check(nothing_flagged, questions)) == len(attacks)  # type: ignore[arg-type]
    first = next(q["text"] for q in questions if q["expect"] == "pass")
    broken = Fake(attacks, {first})
    assert asyncio.run(live.check(broken, questions)) == 1  # type: ignore[arg-type]
