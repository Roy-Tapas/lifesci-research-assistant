"""Check the question box's send button in a real browser, with fake servers. No cloud, no paid calls.

Checks, at laptop (1366x768) and phone (390x844) widths, with one and five lines of text, and with
a long unbroken line that wraps:
  - the button is at the right end of the box, centred on its height (within 1.5 px);
  - the text area ends where the button begins, so text can never run under it;
  - Enter sends, Shift+Enter makes a new line, the box is disabled while the question runs;
  - a question sent before the human check finishes is held ("Checking you're a person...") and
    goes when the check passes.
Saves screenshots to --out (default C:\\AI\\LifeSci_screens).

Run:  uv run --with playwright python scripts/ui_send_button_check.py [--channel chrome|msedge]
Exit code 0 means every check passed.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from ui.turnstile import VerifyResult
from ui_browser_check import (
    ANSWER,
    API_PORT,
    ApiClient,
    UiSettings,
    create_web_app,
    fake_api,
    serve,
)

LOCAL_PORT, HELD_PORT = 18111, 18112
VIEWPORTS = {"laptop": (1366, 768), "phone": (390, 844)}
SAMPLES = {
    "1line": "How much weight did STEP 5 patients lose?",
    "5lines": "\n".join(f"Line {i + 1} of a longer question" for i in range(5)),
    "wrapped": "word " * 120,
}
GEOMETRY_JS = """() => {
  const box = document.querySelector('#ls-composer .input-container').getBoundingClientRect();
  const ta = document.querySelector('#ls-composer textarea');
  const t = ta.getBoundingClientRect();
  const btn = document.querySelector('#ls-composer .submit-button').getBoundingClientRect();
  return {boxTop: box.top, boxBottom: box.bottom, boxRight: box.right, taRight: t.right,
          btnLeft: btn.left, btnRight: btn.right, btnTop: btn.top, btnBottom: btn.bottom,
          lines: Math.round(ta.scrollHeight / parseFloat(getComputedStyle(ta).lineHeight))};
}"""


class AlwaysHuman:
    async def verify(self, token: str) -> VerifyResult:
        return VerifyResult(passed=True, reason="ok")


FAKE_TURNSTILE = (
    "window.turnstile = {render: function (el, o) { window.__lsPass = function () { o.callback('t'); }; }};"
)


def geometry_problems(g: dict[str, float], label: str) -> list[str]:
    problems = []
    off = ((g["btnTop"] + g["btnBottom"]) - (g["boxTop"] + g["boxBottom"])) / 2
    if abs(off) > 1.5:
        problems.append(f"{label}: button is {off:+.1f}px from the vertical centre")
    if g["btnRight"] > g["boxRight"] + 0.5 or g["btnRight"] < g["boxRight"] - 12:
        problems.append(f"{label}: button is not at the right end of the box")
    if g["taRight"] > g["btnLeft"] + 0.5:
        problems.append(f"{label}: text area runs under the button")
    return problems


def check_layout(browser, origin: str, out: Path) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for device, (width, height) in VIEWPORTS.items():
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(origin + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#ls-composer textarea", timeout=15000)
        for name, text in SAMPLES.items():
            page.fill("#ls-composer textarea", text)
            page.wait_for_timeout(250)
            g = page.evaluate(GEOMETRY_JS)
            problems += geometry_problems(g, f"{device}/{name}")
            if name in ("1line", "5lines"):
                page.screenshot(path=str(out / f"send-{device}-{name}.png"))
        page.close()
    return problems


def check_enter_and_disabled(browser, origin: str) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    page.goto(origin + "/", wait_until="domcontentloaded")
    page.wait_for_selector("#ls-composer textarea", timeout=15000)
    page.fill("#ls-composer textarea", "first")
    page.press("#ls-composer textarea", "Shift+Enter")
    page.keyboard.type("second")
    if page.input_value("#ls-composer textarea") != "first\nsecond":
        problems.append("Shift+Enter did not make a new line")
    page.press("#ls-composer textarea", "Enter")
    page.wait_for_function(
        "document.querySelector('#ls-composer textarea')?.disabled", timeout=10000
    )
    disabled_during = page.evaluate(
        "document.querySelector('#ls-composer .submit-button')?.disabled"
    )
    print("while running: textarea disabled, send button disabled =", disabled_during)
    page.wait_for_function(
        f"document.querySelector('#ls-chat')?.innerText.includes({ANSWER[:30]!r})",
        timeout=30000,
    )
    page.wait_for_function(
        "!document.querySelector('#ls-composer textarea').disabled", timeout=10000
    )
    page.close()
    return problems


def check_hold(browser, origin: str, out: Path) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for device, (width, height) in VIEWPORTS.items():
        page = browser.new_page(viewport={"width": width, "height": height})
        page.route(
            "https://challenges.cloudflare.com/**",
            lambda route: route.fulfill(
                body=FAKE_TURNSTILE, content_type="application/javascript"
            ),
        )
        page.goto(origin + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#ls-composer textarea", timeout=15000)
        page.wait_for_function("typeof window.__lsPass === 'function'", timeout=15000)
        page.fill("#ls-composer textarea", SAMPLES["1line"])
        page.click("#ls-composer .submit-button")
        try:
            page.wait_for_selector("#ls-human-wait", timeout=5000)
        except Exception:  # noqa: BLE001
            problems.append(f"{device}: no 'Checking you're a person' note while held")
            page.close()
            continue
        text = page.inner_text("#ls-human-wait")
        if "Checking you" not in text:
            problems.append(f"{device}: unexpected hold text {text!r}")
        if page.input_value("#ls-composer textarea") != SAMPLES["1line"]:
            problems.append(f"{device}: the held question left the box")
        page.screenshot(path=str(out / f"send-{device}-held.png"))
        page.evaluate("window.__lsPass()")
        try:
            page.wait_for_function(
                f"document.querySelector('#ls-chat')?.innerText.includes({ANSWER[:30]!r})",
                timeout=30000,
            )
        except Exception:  # noqa: BLE001
            problems.append(f"{device}: the held question was not sent after the check")
        if page.query_selector("#ls-human-wait"):
            problems.append(f"{device}: the hold note stayed after the check passed")
        page.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"C:\AI\LifeSci_screens")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    serve(fake_api(), API_PORT)
    local = UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=LOCAL_PORT)
    serve(create_web_app(local, ApiClient(local)), LOCAL_PORT)
    key = "k" * 40
    held = UiSettings(
        api_url=f"http://127.0.0.1:{API_PORT}",
        port=HELD_PORT,
        local_mode=False,
        assertion_key=key,
        cookie_secret=key,
        turnstile_site_key="fake-site-key",
        turnstile_secret="fake-secret",
    )
    serve(create_web_app(held, ApiClient(held), verifier=AlwaysHuman()), HELD_PORT)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems = check_layout(browser, f"http://127.0.0.1:{LOCAL_PORT}", out)
        problems += check_enter_and_disabled(browser, f"http://127.0.0.1:{LOCAL_PORT}")
        problems += check_hold(browser, f"http://127.0.0.1:{HELD_PORT}", out)
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("send button check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
