"""Check, in a real browser with fake servers, that the whole notice under the question box is
visible without scrolling on short phone screens, with the question box and send button too, and
that "About this demo" works. No cloud, no paid calls.

Phones 360/390/430 wide at 560/640/740 high, a tablet (820x1180) and a laptop (1366x768); with an
empty chat and after a long answer. For each: every word of the notice is inside the window and
inside the page frame (nothing clipped, nothing scrolled away), the button is the last thing on the
line and a tap on it opens the text (and it stays on screen), the box and the send button are on
screen, nothing is covered, and the page itself does not scroll.
Saves notice-{w}x{h}-{empty,long}.png to --out.
Run:  uv run --with playwright python scripts/ui_phone_notice_check.py [--channel chrome|msedge] [--probe]
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import ui_browser_check as b
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.web import create_web_app

API_PORT, UI_PORT = 18191, 18192
SIZES = [(w, h) for w in (360, 390, 430) for h in (560, 640, 740)] + [(820, 1180), (1366, 768)]
LONG = " ".join(
    f"Paragraph {i}: semaglutide 2.4 mg lowered body weight by 14.9% over 68 weeks in adults with obesity [P1]."
    for i in range(1, 30)
)

MEASURE = """() => {
  const vw = innerWidth, vh = innerHeight;
  const frame = document.querySelector('gradio-app').getBoundingClientRect();
  const line = document.querySelector('.ls-about-line');
  const btn = document.querySelector('.ls-about-btn');
  const box = document.querySelector('#ls-composer');
  const send = document.querySelector('#ls-composer .submit-button');
  const r = (e) => { const x = e.getBoundingClientRect(); return {l: x.left, t: x.top, r: x.right, b: x.bottom, w: x.width, h: x.height}; };
  // every rendered line box of the notice text
  const range = document.createRange(); range.selectNodeContents(line);
  const rects = [...range.getClientRects()].filter(x => x.width > 0).map(x => ({l: x.left, t: x.top, r: x.right, b: x.bottom}));
  const cx = btn.getBoundingClientRect(); const px = cx.left + cx.width / 2, py = cx.top + cx.height / 2;
  const top = document.elementFromPoint(px, py);
  const clipped = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p); if (/(hidden|clip|auto|scroll)/.test(s.overflowY) || /(hidden|clip)/.test(s.overflowX)) {
        const q = p.getBoundingClientRect(); const x = e.getBoundingClientRect();
        if (x.bottom > q.bottom + 0.5 || x.top < q.top - 0.5 || x.right > q.right + 0.5 || x.left < q.left - 0.5) return (p.id || p.className || p.tagName).toString().slice(0, 40); } } return ''; };
  return {vw, vh, frame: {t: frame.top, b: frame.bottom, l: frame.left, r: frame.right}, line: r(line), btn: r(btn), rects,
          box: r(box), send: r(send), hit: top === btn || btn.contains(top), clippedBy: clipped(line), btnClippedBy: clipped(btn),
          boxClippedBy: clipped(box), sendClippedBy: clipped(send),
          scroll: [document.documentElement.scrollHeight - innerHeight, document.body.scrollHeight - innerHeight],
          chat: r(document.querySelector('#ls-chat')), text: line.innerText,
          inner: getComputedStyle(document.documentElement).getPropertyValue('--ls-inner').trim(),
          dvh: CSS.supports('height', '100dvh')};
}"""


def inside(x, m, pad=0.5) -> bool:  # type: ignore[no-untyped-def]
    f = m["frame"]
    return x["l"] >= f["l"] - pad and x["r"] <= f["r"] + pad and x["t"] >= f["t"] - pad and x["b"] <= f["b"] + pad and x["b"] <= m["vh"] + pad


def verify(m, tag, problems, page=None) -> None:  # type: ignore[no-untyped-def]
    if "Questions are sent to Anthropic" not in m["text"] or not m["text"].rstrip().endswith("About this demo"):
        problems.append(f"{tag}: the notice text is not whole: {m['text']!r}")
    for i, x in enumerate(m["rects"]):
        if not inside(x, m):
            problems.append(f"{tag}: notice line box {i} is outside the visible frame: {x} frame {m['frame']} vh {m['vh']}")
    if not inside(m["btn"], m):
        problems.append(f"{tag}: the About button is outside the visible frame")
    if m["clippedBy"] or m["btnClippedBy"]:
        problems.append(f"{tag}: the notice is clipped by {m['clippedBy'] or m['btnClippedBy']}")
    if not m["hit"]:
        problems.append(f"{tag}: something covers the About button")
    for name in ("box", "send"):
        if not inside(m[name], m):
            problems.append(f"{tag}: the {name} is outside the visible frame")
        if m[name + "ClippedBy"]:
            problems.append(f"{tag}: the {name} is clipped by {m[name + 'ClippedBy']}")
    if m["btn"]["t"] < m["box"]["b"] - 0.5:
        problems.append(f"{tag}: the notice is above the box")
    # The cause of the cut-off notice on real phones: 100vh is the height with the browser's bars
    # hidden. The page must size itself with dvh (or from the visible window): a desktop browser
    # cannot show the difference, so the rule itself is checked.
    if m["dvh"] and "dvh" not in m["inner"]:
        problems.append(f"{tag}: the page height is {m['inner']!r}, not dvh: a phone's bottom bar would cover the notice")
    if max(m["scroll"]) > 1:
        problems.append(f"{tag}: the page scrolls by {m['scroll']}")


def check(browser, origin: str, out: Path, probe: bool) -> list[str]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    for width, height in SIZES:
        for state in ("empty", "long"):
            tag = f"{width}x{height}/{state}"
            page = browser.new_page(viewport={"width": width, "height": height}, has_touch=width < 600, is_mobile=width < 600)
            page.goto(f"{origin}/", wait_until="domcontentloaded")
            page.wait_for_selector("#ls-composer textarea", timeout=20000)
            page.wait_for_function("/\\d of \\d/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000)
            page.wait_for_timeout(600)
            if state == "long":
                page.fill("#ls-composer textarea", "Tell me everything about STEP 5")
                page.keyboard.press("Enter")
                page.wait_for_function("document.querySelector('#ls-status')?.innerText.includes('Finished')", timeout=30000)
                page.wait_for_timeout(1000)
            m = page.evaluate(MEASURE)
            before = len(problems)
            verify(m, tag, problems)
            # tap the button: the text opens and stays on screen
            page.tap(".ls-about-btn") if width < 600 else page.click(".ls-about-btn")
            page.wait_for_timeout(400)
            opened = page.evaluate("""() => { const b = document.querySelector('#ls-about-body'); const r = b.getBoundingClientRect();
              return {hidden: b.hidden, l: r.left, t: r.top, r: r.right, b: r.bottom, vw: innerWidth, vh: innerHeight,
                      expanded: document.querySelector('.ls-about-btn').getAttribute('aria-expanded')}; }""")
            if opened["hidden"] or opened["expanded"] != "true":
                problems.append(f"{tag}: tapping About this demo did not open the text")
            elif opened["l"] < -0.5 or opened["r"] > opened["vw"] + 0.5 or opened["t"] < -0.5 or opened["b"] > opened["vh"] + 0.5:
                problems.append(f"{tag}: the opened About text is outside the window: {opened}")
            page.screenshot(path=str(out / f"notice-{width}x{height}-{state}-open.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            page.screenshot(path=str(out / f"notice-{width}x{height}-{state}.png"))
            print(f"{tag}: lines={len(m['rects'])} notice bottom={m['btn']['b']:.0f}/{m['vh']} frame bottom={m['frame']['b']:.0f} chat h={m['chat']['h']:.0f} "
                  f"{'ok' if len(problems) == before else 'PROBLEM'}")
            page.close()
    return [] if probe else problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"C:\AI\LifeSci_screens")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    api = b.fake_api()
    # a long answer
    b.ANSWER = LONG
    b.serve(api, API_PORT)
    s = UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=UI_PORT)
    b.serve(create_web_app(s, ApiClient(s)), UI_PORT)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems = check(browser, f"http://127.0.0.1:{UI_PORT}", out, args.probe)
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("phone notice check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
