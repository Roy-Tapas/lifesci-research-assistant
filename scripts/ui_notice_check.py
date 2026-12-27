"""Check the line under the question box and its "About this demo" button in a real browser, with
fake servers. No cloud, no paid calls.

Checks at laptop (1366x768) and phone (390x844) widths, light and dark theme:
  - the line is small (13 px) and muted gray, and its real contrast against the real background
    behind it is at least 4.5:1;
  - the button is closed by default (aria-expanded=false, text hidden) and the long old notice is
    not on the page;
  - keyboard only: Tab reaches the button, Enter opens it, Escape closes it and returns focus to
    it, Space opens it again; a click elsewhere closes it;
  - opening and closing never moves the question box, the send button or the chat (within 0.5 px),
    and the open text stays inside the window;
  - the open text carries the live limit and reset time.
Saves about-{laptop,phone}-{closed,open}.png to --out. Prints the chat area's height.

Run:  uv run --with playwright python scripts/ui_notice_check.py [--channel chrome|msedge]
Exit code 0 means every check passed.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import ui_browser_check as b
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.web import create_web_app

PORT = 18151
VIEWPORTS = {"laptop": (1366, 768), "phone": (390, 844)}

GEOMETRY = """() => {
  const r = (sel) => { const e = document.querySelector(sel); if (!e) return null;
    const x = e.getBoundingClientRect(); return [x.left, x.top, x.width, x.height]; };
  return {chat: r('#ls-chat'), box: r('#ls-composer'), send: r('#ls-composer .submit-button'),
          line: r('.ls-about-line'), btn: r('.ls-about-btn'), body: r('#ls-about-body'),
          counter: r('#ls-count')};
}"""

CONTRAST = """() => {
  function parse(c) { const m = c.match(/rgba?\\(([^)]+)\\)/); if (!m) return null;
    const p = m[1].split(',').map(Number); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
  function lum(c) { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); }
  const line = document.querySelector('.ls-about-line');
  const fg = parse(getComputedStyle(line).color);
  let bg = null;
  for (let e = line; e; e = e.parentElement) {   // the first opaque background behind the line
    const c = parse(getComputedStyle(e).backgroundColor);
    if (c && c.a === 1) { bg = c; break; }
  }
  if (!bg) bg = {r: 255, g: 255, b: 255, a: 1};
  const hi = Math.max(lum(fg), lum(bg)), lo = Math.min(lum(fg), lum(bg));
  return {ratio: (hi + 0.05) / (lo + 0.05), size: parseFloat(getComputedStyle(line).fontSize),
          color: getComputedStyle(line).color, background: `rgb(${bg.r}, ${bg.g}, ${bg.b})`};
}"""


def same(a, c, tol=0.5):  # type: ignore[no-untyped-def]
    return a is not None and c is not None and all(abs(x - y) <= tol for x, y in zip(a, c, strict=True))


def check(browser, origin: str, out: Path) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for theme in ("light", "dark"):
        for device, (width, height) in VIEWPORTS.items():
            tag = f"{device}/{theme}"
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.wait_for_selector(".ls-about-btn", timeout=20000)
            # a real number, not the "- of 5" shown while the page's load event has not finished
            page.wait_for_function(
                "/\\d of 5/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000
            )
            if theme == "dark":
                page.evaluate("document.body.classList.add('dark'); document.documentElement.classList.add('dark')")
            page.wait_for_timeout(800)
            errors = page.evaluate(
                "[...document.querySelectorAll('.toast-body, .error')].filter(e => e.offsetParent !== null).length"
                " + (document.body.innerText.includes('Method Not Allowed') ? 1 : 0)"
            )
            if errors:
                problems.append(f"{tag}: the page shows {errors} error element(s)")
            # closed by default, and the old long notice is gone
            if page.get_attribute(".ls-about-btn", "aria-expanded") != "false":
                problems.append(f"{tag}: not closed by default")
            if page.is_visible("#ls-about-body"):
                problems.append(f"{tag}: the text is visible while closed")
            text = page.inner_text("#ls-main") if page.query_selector("#ls-main") else page.inner_text("body")
            if "free personal demo" in text:
                problems.append(f"{tag}: the long notice is still visible")
            # small, muted, readable
            c = page.evaluate(CONTRAST)
            if c["size"] > 13.01:
                problems.append(f"{tag}: the line is {c['size']}px, not small")
            if c["ratio"] < 4.5:
                problems.append(f"{tag}: contrast {c['ratio']:.2f}:1 is below 4.5:1 ({c['color']} on {c['background']})")
            print(f"{tag}: font {c['size']}px, contrast {c['ratio']:.2f}:1 ({c['color']} on {c['background']})")
            closed = page.evaluate(GEOMETRY)
            print(f"{tag}: chat height {closed['chat'][3]:.0f}px, line height {closed['line'][3]:.0f}px")
            if theme == "light":
                page.screenshot(path=str(out / f"about-{device}-closed.png"))
            # keyboard only
            page.focus("#ls-composer textarea")
            reached = False
            for _ in range(8):
                page.keyboard.press("Tab")
                if page.evaluate("document.activeElement && document.activeElement.classList.contains('ls-about-btn')"):
                    reached = True
                    break
            if not reached:
                problems.append(f"{tag}: Tab never reached the button")
            else:
                page.keyboard.press("Enter")
                if page.get_attribute(".ls-about-btn", "aria-expanded") != "true" or not page.is_visible("#ls-about-body"):
                    problems.append(f"{tag}: Enter did not open it")
                opened = page.evaluate(GEOMETRY)
                for name in ("chat", "box", "send", "line", "counter"):
                    if not same(closed[name], opened[name]):
                        problems.append(f"{tag}: opening moved the {name}: {closed[name]} -> {opened[name]}")
                body = opened["body"]
                if body[1] + body[3] > opened["box"][1] + 0.5:
                    problems.append(f"{tag}: the open text overlaps the question box: {body} vs {opened['box']}")
                hit = page.evaluate(
                    "(() => { const s = document.querySelector('#ls-composer .submit-button').getBoundingClientRect();"
                    " const e = document.elementFromPoint(s.left + s.width / 2, s.top + s.height / 2);"
                    " return !!(e && e.closest('#ls-composer .submit-button')); })()"
                )
                if not hit:
                    problems.append(f"{tag}: the send button is covered while the text is open")
                if abs(body[0] - opened["box"][0]) > 1.5 or abs(body[2] - opened["box"][2]) > 1.5:
                    problems.append(f"{tag}: the open text is not as wide as the box and aligned to it: {body} vs {opened['box']}")
                if not 3 <= opened["box"][1] - (body[1] + body[3]) <= 9:
                    problems.append(f"{tag}: the open text is not just above the box: {body} vs {opened['box']}")
                if body[1] < -0.5:
                    problems.append(f"{tag}: the open text starts above the window: {body}")
                if body[0] < -0.5 or body[1] < -0.5 or body[0] + body[2] > width + 0.5:
                    problems.append(f"{tag}: the open text leaves the window: {body}")
                body_text = page.inner_text("#ls-about-body")
                for part in ("free personal demo", "5 questions a day", "Limits reset at", "Cloudflare" if False else "A small cookie"):
                    if part not in body_text:
                        problems.append(f"{tag}: the open text lacks {part!r}")
                if theme == "light":
                    page.screenshot(path=str(out / f"about-{device}-open.png"))
                page.keyboard.press("Escape")
                focused = page.evaluate("document.activeElement && document.activeElement.classList.contains('ls-about-btn')")
                if page.get_attribute(".ls-about-btn", "aria-expanded") != "false" or not focused:
                    problems.append(f"{tag}: Escape did not close it and return focus to the button")
                page.keyboard.press("Space")
                if page.get_attribute(".ls-about-btn", "aria-expanded") != "true":
                    problems.append(f"{tag}: Space did not open it")
                page.mouse.click(width / 2, 120)  # somewhere else
                if page.get_attribute(".ls-about-btn", "aria-expanded") != "false":
                    problems.append(f"{tag}: a click elsewhere did not close it")
                after = page.evaluate(GEOMETRY)
                if not same(closed["send"], after["send"]):
                    problems.append(f"{tag}: the send button is not back where it was")
            page.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"C:\AI\LifeSci_screens")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    b.serve(b.fake_api(), b.API_PORT)
    s = UiSettings(api_url=f"http://127.0.0.1:{b.API_PORT}", port=PORT)
    b.serve(create_web_app(s, ApiClient(s)), PORT)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems = check(browser, f"http://127.0.0.1:{PORT}", out)
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("notice check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
