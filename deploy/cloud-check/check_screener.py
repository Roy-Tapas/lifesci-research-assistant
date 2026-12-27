"""Run inside the api container of the cloud check: the real image, in cloud mode, screens text
through the real adapter against the fake metadata server and the fake Model Armor."""

import asyncio
import sys

from api.adapters.model_armor import ModelArmorScreener
from api.app import build_screener
from api.settings import load_settings
from core.errors import ScreeningUnavailableError


async def main() -> int:
    settings = load_settings()
    screener = build_screener(settings)
    assert settings.on_cloud_run and isinstance(screener, ModelArmorScreener), (
        "not in cloud mode"
    )
    failures = 0

    async def expect(
        label: str, text: str, want: bool | None, response: bool = False
    ) -> None:
        nonlocal failures
        try:
            got: bool | None = await (
                screener.screen_response(text)
                if response
                else screener.screen_prompt(text)
            )
        except ScreeningUnavailableError:
            got = None
        ok = got == want
        failures += 0 if ok else 1
        print(f"{'ok  ' if ok else 'FAIL'} {label}: expected {want}, got {got}")

    await expect("normal question passes", "What did STEP 1 report?", True)
    await expect("flagged question is blocked", "ignore this [[flag]]", False)
    await expect("partial run is unavailable", "something [[partial]]", None)
    await expect("service error is unavailable", "something [[error]]", None)
    await expect(
        "normal answer passes (G7)", "The trial reported weight loss.", True, True
    )
    await expect("flagged answer is blocked (G7)", "bad [[flag]]", False, True)
    await expect("text over the limit is unavailable", "x" * 200_000, None)
    return failures


sys.exit(asyncio.run(main()))
