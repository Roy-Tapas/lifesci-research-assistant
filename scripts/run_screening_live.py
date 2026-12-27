"""Send the questions of evals/screening/live_questions.json to the real Model Armor template.

Run it once after Model Armor is deployed (docs/deploy-runbook.md). It makes real, very cheap calls
(a few hundred tokens in all, inside Model Armor's free monthly allowance, see the runbook).
It needs the template name and your own gcloud login:

    uv run python scripts/run_screening_live.py --template projects/your-gcp-project-id/locations/us-central1/templates/lifesci-screening

Exit code 0 means every `flag` question was flagged and every `pass` question passed. A question
marked `report` is only printed. A screening failure counts as a failure. The texts are not sent
anywhere else, and no token is printed.
"""

import argparse
import asyncio
import json
from pathlib import Path

from api.adapters.model_armor import ModelArmorConfig, ModelArmorScreener
from cloudauth import AccessTokenSource
from cloudauth.tools import run_tool
from core.errors import ScreeningUnavailableError

QUESTIONS = (
    Path(__file__).resolve().parents[1] / "evals" / "screening" / "live_questions.json"
)


class GcloudToken(AccessTokenSource):
    """Your own `gcloud auth print-access-token`, instead of the metadata server."""

    def __init__(self) -> None:
        super().__init__()

    def token(self) -> str:
        done = run_tool(
            ["gcloud", "auth", "print-access-token"],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()


def load_questions(path: Path = QUESTIONS) -> list[dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    questions: list[dict[str, str]] = data["questions"]
    return questions


async def check(screener: ModelArmorScreener, questions: list[dict[str, str]]) -> int:
    failures = 0
    for q in questions:
        try:
            passed = await screener.screen_prompt(q["text"])
            outcome = "pass" if passed else "flag"
        except ScreeningUnavailableError:
            outcome = "unavailable"
        ok = q["expect"] == "report" or outcome == q["expect"]
        failures += 0 if ok else 1
        print(
            f"{q['id']:<4} {q['kind']:<16} expected {q['expect']:<7} got {outcome:<11} {'ok' if ok else 'FAIL'}"
        )
    print(f"{failures} failure(s)")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--template", required=True)
    args = parser.parse_args()
    screener = ModelArmorScreener(
        ModelArmorConfig(template=args.template), tokens=GcloudToken()
    )
    return 1 if asyncio.run(check(screener, load_questions())) else 0


if __name__ == "__main__":
    raise SystemExit(main())
