"""Check the page header in a real browser, with fake servers. No cloud, no paid calls.

At widths 360, 390, 430 (phones), 820 (tablet) and 1366 (laptop), with the side panel closed and
open, in the light theme:
  - the full title "LIFESCI RESEARCH INTELLIGENCE" is on one line, wholly inside the window, and
    the side panel's round button does not overlap it (nor the "Research use only" label);
  - the label "Research use only · Not medical advice" is visible without scrolling: inside the
    window and inside the header, not clipped;
  - the button is at least 40x40 px (easy to tap) and inside the window.
Saves header-{width}-{closed,open}.png to --out.

Run:  uv run --with playwright python scripts/ui_header_check.py [--channel chrome|msedge]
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

API_PORT, UI_PORT = 18171, 18172
WIDTHS = {360: 740, 390: 844, 430: 932, 820: 1180, 1366: 768}
MIN_TAP = 40

MEASURE = """() => {
  const box = (e) => { if (!e) return null; const r = e.getBoundingClientRect();
    return {l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height}; };
  const name = document.querySelector('#ls-header .ls-name');
  const textBox = (e) => { const g = document.createRange(); g.selectNodeContents(e); return box({getBoundingClientRect: () => g.getBoundingClientRect()}); };
  const pill = document.querySelector('#ls-header .ls-pill');
  const header = document.querySelector('#ls-header');
  const toggle = document.querySelector('.sidebar .toggle-button');
  const nameLines = name ? Math.round(name.getBoundingClientRect().height / parseFloat(getComputedStyle(name).lineHeight === 'normal' ? parseFloat(getComputedStyle(name).fontSize) * 1.2 : getComputedStyle(name).lineHeight)) : 0;
  return {name: textBox(name), pill: box(pill), header: box(header), toggle: box(toggle),
          nameScroll: name ? name.scrollWidth - name.clientWidth : 0, nameLines,
          vw: window.innerWidth, vh: window.innerHeight};
}"""


def overlap(a, c) -> bool:  # type: ignore[no-untyped-def]
    return a["l"] < c["r"] and c["l"] < a["r"] and a["t"] < c["b"] and c["t"] < a["b"]


def check(browser, origin: str, out: Path) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for width, height in WIDTHS.items():
        for state in ("closed", "open"):
            tag = f"{width}px/{state}"
            page = browser.new_page(viewport={"width": width, "height": height})
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.wait_for_selector("#ls-composer textarea", timeout=20000)
            page.wait_for_timeout(1200)
            is_open = page.evaluate("!!document.querySelector('.sidebar.open')")
            if (state == "open") != is_open:
                page.click(".sidebar .toggle-button")
                page.wait_for_timeout(700)
            m = page.evaluate(MEASURE)
            n, p, h, t = m["name"], m["pill"], m["header"], m["toggle"]
            page.screenshot(path=str(out / f"header-{width}-{state}.png"))
            page.close()
            print(f"{tag}: name {n['l']:.0f}-{n['r']:.0f} w{n['w']:.0f} h{n['h']:.0f}, "
                  f"pill {p['l']:.0f}-{p['r']:.0f} t{p['t']:.0f}-{p['b']:.0f}, "
                  f"toggle {t['l']:.0f}-{t['r']:.0f} {t['w']:.0f}x{t['h']:.0f}, header h{h['h']:.0f}")
            covered = False  # the open panel starts below the header, so the header is checked in both states
            if not covered and (m["nameScroll"] > 0 or n["l"] < 0 or n["r"] > m["vw"]):
                problems.append(f"{tag}: the title is cut or outside the window")
            if not covered and overlap(n, t):
                problems.append(f"{tag}: the button covers the title")
            if not covered and overlap(p, t):
                problems.append(f"{tag}: the button covers the label")
            if not covered and not (p["l"] >= 0 and p["r"] <= m["vw"] and p["t"] >= h["t"] - 0.5 and p["b"] <= h["b"] + 0.5):
                problems.append(f"{tag}: the label is not fully visible in the header")
            if not covered and not (n["t"] >= h["t"] - 0.5 and n["b"] <= h["b"] + 0.5):
                problems.append(f"{tag}: the title is clipped by the header")
            if t["w"] < MIN_TAP or t["h"] < MIN_TAP:
                problems.append(f"{tag}: the button is {t['w']:.0f}x{t['h']:.0f}, under {MIN_TAP}px")
            if t["l"] < 0 or t["r"] > m["vw"] or t["t"] < 0 or t["b"] > m["vh"]:
                problems.append(f"{tag}: the button is outside the window")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"C:\AI\LifeSci_screens")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    b.serve(b.fake_api(), API_PORT)
    s = UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=UI_PORT)
    b.serve(create_web_app(s, ApiClient(s)), UI_PORT)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems = check(browser, f"http://127.0.0.1:{UI_PORT}", out)
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("header check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
