"""Check, in a real browser with fake servers, that the page shows no loading bar, border pulse or
Gradio timer at any moment of a question: before, right after sending, while it runs, after the
answer, and after a reload. No cloud, no paid calls.

Progress must still be told in words in the Status panel. The coloured border of the question box
while it is in use must stay.

Moments are checked at laptop (1366x768) and phone (390x844) widths, in the light and dark theme.
What counts as a loading indicator: any running CSS animation or transition on the page (except the
page's own, none), any visible element whose class names a Gradio loader (generating, pending,
progress, eta, loader, timer, translucent), any orange-ish border or background, and a visible
Gradio elapsed-time text ("1.2s") outside the Status panel's own words.

Saves loading-{laptop,phone}-{moment}.png to --out.
Run:  uv run --with playwright python scripts/ui_loading_check.py [--channel chrome|msedge] [--probe]
Exit code 0 means every check passed.
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

sys.path.insert(0, str(Path(__file__).parent))
import ui_browser_check as b
from core.contracts import Citation, ResearchResult, RunEvent, RunStatus
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.web import create_web_app

API_PORT, UI_PORT = 18161, 18162
VIEWPORTS = {"laptop": (1366, 768), "phone": (390, 844)}
QUESTION = "How much weight did STEP 5 patients lose?"

# every sign of a loader that is on the page right now
SCAN = """() => {
  const found = [];
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0'; };
  const name = (e) => (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') +
    (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).slice(0, 4).join('.') : ''));
  for (const a of document.getAnimations()) {
    const t = a.effect && a.effect.target;
    if (a.playState === 'running' && t && vis(t)) found.push('animation ' + (a.animationName || a.transitionProperty || '?') + ' on ' + name(t));
  }
  const loader = /(^|[\\s_-])(generating|pending|progress|progress-bar|progress-text|eta-bar|loader|loading|timer|translucent|meta-text)([\\s_-]|$)/i;
  for (const e of document.querySelectorAll('body *')) {
    if (!(typeof e.className === 'string') || !vis(e)) continue;
    if (e.className.split(/\\s+/).some(c => loader.test(c)) && !e.className.includes('ls-pending')) found.push('class ' + name(e));
  }
  const orange = (c) => { const m = c.match(/rgba?\\(([^)]+)\\)/); if (!m) return false;
    const [r, g, b, a = 1] = m[1].split(',').map(Number);
    return a > 0.05 && r > 200 && g > 80 && g < 190 && b < 90; };
  // not loaders: the selected tab's mark and the form controls, whose coloured border is kept
  for (const e of document.querySelectorAll('body *')) {
    if (!vis(e) || e.matches('button[role=tab], button.selected, input, textarea') || e.closest('#ls-composer')) continue;
    const s = getComputedStyle(e);
    for (const p of ['borderTopColor', 'borderBottomColor', 'borderLeftColor', 'borderRightColor', 'backgroundColor', 'outlineColor', 'boxShadow']) {
      if (p === 'boxShadow' ? orange(s[p].split(' ').slice(0, 4).join(' ')) : (orange(s[p]) && (p.startsWith('border') || p === 'outlineColor' ? (p === 'outlineColor' ? s.outlineStyle !== 'none' : true) && parseFloat(s[p.replace('Color', 'Width')]) > 0 : true)))
        { found.push('orange ' + p + ' on ' + name(e)); break; }
    }
  }
  const timer = [...document.querySelectorAll('body *')].filter(e => vis(e) && e.children.length === 0 && /^\\d+(\\.\\d+)?\\s?s$/.test(e.textContent.trim()) && !e.closest('#ls-status, #ls-chat'));
  for (const e of timer) found.push('timer text ' + name(e) + ' "' + e.textContent.trim() + '"');
  return [...new Set(found)];
}"""

OUTCOME = {"abstain": False}  # the fake server abstains while this is set
STATUS = "() => (document.querySelector('#ls-status')?.innerText || '').trim()"


def slow_api() -> FastAPI:
    app = b.fake_api()
    run = uuid.uuid4()
    # replace the events route with a slower stream: three stages, then the answer
    app.router.routes = [r for r in app.router.routes if getattr(r, "path", "") != "/v1/runs/{run_id}/events"]

    @app.get("/v1/runs/{run_id}/events")
    async def events(run_id: uuid.UUID) -> StreamingResponse:
        stages = ["searching", "reading", "drafting"]

        async def stream():  # type: ignore[no-untyped-def]
            for i, st in enumerate(stages, 1):
                ev = RunEvent(run_id=run, seq=i, type="stage", stage=st)
                yield f"data: {ev.model_dump_json()}\n\n"
                await asyncio.sleep(2.5)
            citation = Citation.model_validate(
                {"document_id": "PMC123456", "passage_id": 1, "source_url": "https://europepmc.org/article/PMC/PMC123456",
                 "section": "Results", "quote": "Mean weight change was -14.9%."}
            )
            if OUTCOME["abstain"]:
                result = ResearchResult(run_id=run, status=RunStatus.ABSTAINED, answer="I can't answer that from the indexed articles.")
            else:
                result = ResearchResult(run_id=run, status=RunStatus.SUCCEEDED, answer=b.ANSWER, citations=[citation])
            final = RunEvent(run_id=run, seq=9, type="final", result=result)
            yield f"data: {final.model_dump_json()}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def check(browser, origin: str, out: Path, probe: bool) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for theme in ("light", "dark"):
        for device, (width, height) in VIEWPORTS.items():
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.wait_for_selector("#ls-composer textarea", timeout=20000)
            page.wait_for_function("/\\d of 5/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000)
            if theme == "dark":
                page.evaluate("document.body.classList.add('dark'); document.documentElement.classList.add('dark')")

            def look(moment: str, shot: bool = True, *, page=page, device=device, theme=theme) -> None:  # type: ignore[no-untyped-def]
                found = page.evaluate(SCAN)
                tag = f"{device}/{theme}/{moment}"
                print(f"{tag}: {'; '.join(found) if found else 'no loader'}  | status: {page.evaluate(STATUS)[:60]!r}")
                if found and not probe:
                    problems.append(f"{tag}: {found}")
                if shot and theme == "light":
                    page.screenshot(path=str(out / f"loading-{device}-{moment}.png"))

            page.wait_for_timeout(800)
            look("1-before")
            page.focus("#ls-composer textarea")
            page.wait_for_timeout(300)
            look("2-focused")
            page.fill("#ls-composer textarea", QUESTION)
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            look("3-sent")
            for i, ms in enumerate((900, 1800, 2600), 4):
                page.wait_for_timeout(ms)
                look(f"{i}-running")
                if "answered" in page.evaluate(STATUS):
                    break
            page.wait_for_function("document.querySelector('#ls-status')?.innerText.includes('Finished')", timeout=30000)
            page.wait_for_timeout(1200)
            look("7-answered")
            status = page.evaluate(STATUS)
            if "Finished: answered" not in status:
                problems.append(f"{device}/{theme}: Status lacks 'Finished: answered': {status!r}")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#ls-composer textarea", timeout=20000)
            page.wait_for_timeout(300)
            look("8-reload-early", shot=False)
            page.wait_for_timeout(2500)
            look("9-reload-settled")
            page.close()
    # an abstained run reads "Finished: not answered" (the stored value stays "abstained")
    OUTCOME["abstain"] = True
    try:
        for device, (width, height) in VIEWPORTS.items():
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.wait_for_selector("#ls-composer textarea", timeout=20000)
            page.wait_for_function("/\\d of 5/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000)
            page.fill("#ls-composer textarea", "What is the capital of France?")
            page.keyboard.press("Enter")
            page.wait_for_function("document.querySelector('#ls-status')?.innerText.includes('Finished')", timeout=30000)
            page.wait_for_timeout(1200)
            found = page.evaluate(SCAN)
            status = page.evaluate(STATUS)
            print(f"{device}/light/10-not-answered: {'; '.join(found) if found else 'no loader'}  | status: {status[-40:]!r}")
            if found:
                problems.append(f"{device}/not-answered: {found}")
            if "Finished: not answered" not in status or "abstained" in status or "Finished: answered" in status:
                problems.append(f"{device}: Status should say 'Finished: not answered': {status!r}")
            page.screenshot(path=str(out / f"loading-{device}-10-not-answered.png"))
            page.close()
    finally:
        OUTCOME["abstain"] = False
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"screens")
    parser.add_argument("--probe", action="store_true", help="print what is found, do not fail")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    b.serve(slow_api(), API_PORT)
    s = UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=UI_PORT)
    b.serve(create_web_app(s, ApiClient(s)), UI_PORT)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems = check(browser, f"http://127.0.0.1:{UI_PORT}", out, args.probe)
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("loading check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
