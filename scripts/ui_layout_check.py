"""Measure and check the page layout in a real browser, with fake servers. No cloud, no paid calls.

For 1920x1080, 1366x768 and a 390x844 phone, light and dark theme, side panel open and closed:
  - nothing is cut off: the key parts lie inside the window and inside the border; no text part
    is clipped sideways; the side panel never scrolls sideways;
  - nothing overlaps: the chat, the question box, the notice line, the counter and the links;
  - the human-check box (injected here at the real widget's size, 300x65, with the page's own
    classes) and its two notes cover neither the "Research use only" text nor the question box.
It also prints the answer window's (#ls-chat) width and height, so before and after can be compared.

Run:  uv run --with playwright python scripts/ui_layout_check.py [--channel chrome|msedge]
      [--save before.json] [--no-rules]   (--no-rules: measure only, for code from before the change)
Exit code 0 means every check passed.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import ui_browser_check as b
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.web import create_web_app

PORT = 18161
VIEWPORTS = {"1920x1080": (1920, 1080), "1366x768": (1366, 768), "phone-390x844": (390, 844)}
PARTS = {
    "header": "#ls-header",
    "title": "#ls-header .ls-name",
    "pill": "#ls-header .ls-pill",
    "chat": "#ls-chat",
    "composer": "#ls-composer",
    "notice": ".ls-about-line",
    "counter": "#ls-count",
    "links": ".ls-footer-links",
    "link_text": ".ls-footer-links a",
    "panel": ".sidebar",
    "panel_about": "#ls-about",
    "frame": "gradio-app",
}
# parts that must not overlap each other
NO_OVERLAP = ["chat", "composer", "notice", "counter", "links"]
GEOMETRY = (
    "(parts) => { const out = {}; for (const [k, sel] of Object.entries(parts)) {"
    " const e = document.querySelector(sel); if (!e) { out[k] = null; continue; }"
    " const r = e.getBoundingClientRect();"
    " out[k] = [r.left, r.top, r.width, r.height, e.scrollWidth - e.clientWidth]; } return out; }"
)
SIDE_SCROLL = """() => { const s = document.querySelector('.sidebar'); if (!s) return 0;
  let worst = 0; for (const e of [s, ...s.querySelectorAll('*')]) {
    const cs = getComputedStyle(e); if (cs.display === 'none' || e.closest('.visually-hidden') || e.classList.contains('sr-only')) continue;
    if (e.scrollWidth - e.clientWidth > 2) worst = Math.max(worst, e.scrollWidth - e.clientWidth); } return worst; }"""
CONTRAST = """(sel) => {
  function parse(c) { const m = c.match(/rgba?\\(([^)]+)\\)/); if (!m) return null;
    const p = m[1].split(',').map(Number); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
  function lum(c) { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); }
  const el = document.querySelector(sel); if (!el) return null;
  const fg = parse(getComputedStyle(el).color);
  let bg = null, opacity = 1;
  for (let e = el; e; e = e.parentElement) {
    opacity *= parseFloat(getComputedStyle(e).opacity);
    const c = parse(getComputedStyle(e).backgroundColor);
    if (!bg && c && c.a === 1) bg = c;
  }
  if (!bg) bg = {r: 255, g: 255, b: 255, a: 1};
  const hi = Math.max(lum(fg), lum(bg)), lo = Math.min(lum(fg), lum(bg));
  return {ratio: (hi + 0.05) / (lo + 0.05), opacity: opacity, color: getComputedStyle(el).color,
          size: parseFloat(getComputedStyle(el).fontSize)};
}"""
FONT = """(sel) => { const e = document.querySelector(sel); if (!e) return null;
  const cs = getComputedStyle(e); return {size: parseFloat(cs.fontSize), color: cs.color, opacity: cs.opacity}; }"""
INJECT = """() => {
  const add = (cls, id, w, h) => { const d = document.createElement('div');
    if (cls) d.className = cls; if (id) d.id = id; d.style.width = w + 'px'; d.style.height = h + 'px';
    d.style.boxSizing = 'border-box'; d.textContent = 'x'; document.body.appendChild(d); };
  add('ls-human-box', '', 300, 65);
  add('ls-human-note', 'ls-human-wait', 300, 40);
  add('ls-human-note', 'ls-human-error', 300, 60);
}"""
HUMAN_ZONE = ("ls-human-box", "ls-human-wait", "ls-human-error")


def overlap(a, c):  # type: ignore[no-untyped-def]
    w = min(a[0] + a[2], c[0] + c[2]) - max(a[0], c[0])
    h = min(a[1] + a[3], c[1] + c[3]) - max(a[1], c[1])
    return w > 1 and h > 1


def inside(a, box):  # type: ignore[no-untyped-def]
    return a[0] >= box[0] - 0.5 and a[1] >= box[1] - 0.5 and a[0] + a[2] <= box[0] + box[2] + 0.5 and a[1] + a[3] <= box[1] + box[3] + 0.5


def measure(browser, origin: str, rules: bool) -> tuple[list[str], dict]:  # type: ignore[no-untyped-def]
    problems: list[str] = []
    rows: dict[str, dict] = {}
    for theme in ("light", "dark"):
        for name, (width, height) in VIEWPORTS.items():
            for panel in ("open", "closed"):
                tag = f"{name}/{theme}/panel-{panel}"
                page = browser.new_page(viewport={"width": width, "height": height})
                page.goto(f"{origin}/", wait_until="domcontentloaded")
                page.wait_for_selector(".ls-about-btn", timeout=20000)
                page.wait_for_function(
                    "/\\d of 5/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000
                )
                if theme == "dark":
                    page.evaluate("document.body.classList.add('dark'); document.documentElement.classList.add('dark')")
                page.wait_for_timeout(600)
                is_open = page.evaluate("!!document.querySelector('.sidebar.open')")
                if is_open != (panel == "open"):
                    page.click(".sidebar .toggle-button")
                    page.wait_for_timeout(600)
                if panel == "open":  # long text with long tool names in the panel
                    page.evaluate(
                        "() => { const s = document.querySelector('#ls-status .md') || document.querySelector('#ls-status');"
                        " s.innerHTML = '<p>mcp__kb__get_article_section_with_a_very_long_name_that_must_wrap_and_never_scroll_sideways</p>"
                        "<pre><code>mcp__kb__search_literature_and_then_more_words_in_one_long_unbroken_token_without_spaces</code></pre>'; }"
                    )
                page.wait_for_timeout(200)
                g = page.evaluate(GEOMETRY, PARTS)
                page.evaluate(INJECT)
                page.wait_for_timeout(100)
                human = page.evaluate(
                    "() => ['.ls-human-box', '#ls-human-wait', '#ls-human-error'].map(s => {"
                    " const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })"
                )
                border = page.evaluate("parseFloat(getComputedStyle(document.querySelector('gradio-app')).borderBottomWidth)")
                side_scroll = page.evaluate(SIDE_SCROLL) if panel == "open" else 0
                notice_font = page.evaluate(CONTRAST, ".ls-about-line")
                panel_font = page.evaluate(CONTRAST, "#ls-about p") if panel == "open" else None
                links_font = page.evaluate(FONT, ".ls-footer-links a")  # noqa: F841
                border_color = page.evaluate("getComputedStyle(document.querySelector('gradio-app')).borderBottomColor")
                rows[tag] = {
                    "chat_w": round(g["chat"][2], 1), "chat_h": round(g["chat"][3], 1),
                    "panel_w": round(g["panel"][2], 1) if g["panel"] and panel == "open" else None,
                    "notice_font": notice_font, "panel_about_font": panel_font,
                    "link_text_gap_to_border": (
                        round((g["frame"][1] + g["frame"][3] - border) - (g["link_text"][1] + g["link_text"][3]), 1)
                        if g["link_text"] and g["frame"] else None
                    ),
                }  # fmt: skip
                if rules:
                    if notice_font["size"] != 12 or notice_font["ratio"] < 4.5 or notice_font["opacity"] != 1:
                        problems.append(f"{tag}: notice line is not 12px at >=4.5:1 without opacity: {notice_font}")
                    if panel == "open":
                        if panel_font["size"] != 12 or panel_font["ratio"] < 4.5 or panel_font["opacity"] != 1:
                            problems.append(f"{tag}: panel line is not 12px at >=4.5:1 without opacity: {panel_font}")
                        if panel_font["color"] != notice_font["color"]:
                            problems.append(f"{tag}: panel line colour {panel_font['color']} differs from the notice {notice_font['color']}")
                        if abs(g["panel"][2] - 310) > 1.5 and width > 600:
                            problems.append(f"{tag}: side panel is {g['panel'][2]}px, not about 310")
                    gap = rows[tag]["link_text_gap_to_border"]
                    if gap is None or not 2.5 <= gap <= 6.5:
                        problems.append(f"{tag}: links are {gap}px above the border, not about 4px")
                    if border_color != "rgb(147, 197, 253)":
                        problems.append(f"{tag}: border colour is {border_color}, not #93C5FD")
                    if abs(border - 1) > 0.01:
                        problems.append(f"{tag}: border is {border}px, not 1px")
                    frame = g["frame"]
                    inner = [frame[0], frame[1], frame[2], frame[3]]
                    for key in ("header", "chat", "composer", "notice", "counter", "links", "title", "pill"):
                        if g[key] is None:
                            problems.append(f"{tag}: {key} is missing")
                        elif not inside(g[key], [0, 0, width, height]) or not inside(g[key], inner):
                            problems.append(f"{tag}: {key} is cut off or outside the border: {[round(v) for v in g[key][:4]]}")
                    for key in ("title", "pill", "notice", "counter", "links"):
                        if g[key] and g[key][4] > 1:
                            problems.append(f"{tag}: {key} is clipped sideways by {g[key][4]}px")
                    if side_scroll > 1:
                        problems.append(f"{tag}: the side panel scrolls sideways ({side_scroll}px)")
                    for i, k1 in enumerate(NO_OVERLAP):
                        for k2 in NO_OVERLAP[i + 1 :]:
                            if g[k1] and g[k2] and overlap(g[k1], g[k2]):
                                problems.append(f"{tag}: {k1} overlaps {k2}")
                    covered = [("composer", g["composer"])]
                    if panel == "open" and g["panel_about"]:
                        covered.append(("Research-use-only text", g["panel_about"]))
                    for hn, hr in zip(HUMAN_ZONE, human, strict=True):
                        for cn, cr in covered:
                            if cr and overlap(hr, cr):
                                problems.append(f"{tag}: {hn} covers the {cn}: {[round(v) for v in hr]} vs {[round(v) for v in cr[:4]]}")
                        for cn in ("links", "counter", "notice"):
                            if g[cn] and overlap(hr, g[cn]):
                                problems.append(f"{tag}: {hn} covers the {cn}")
                print(f"{tag}: chat {rows[tag]['chat_w']:.0f}x{rows[tag]['chat_h']:.0f}px, panel {rows[tag]['panel_w']}, "
                      f"link text to border {rows[tag]['link_text_gap_to_border']}px", flush=True)  # fmt: skip
                if theme == "light":
                    shots = Path(r"screens")
                    shots.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(shots / f"layout-{'after' if rules else 'before'}-{name}-{panel}.png"))
                page.close()
    return problems, rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--save", default="")
    parser.add_argument("--no-rules", action="store_true")
    args = parser.parse_args()
    b.serve(b.fake_api(), b.API_PORT)
    s = UiSettings(api_url=f"http://127.0.0.1:{b.API_PORT}", port=PORT)
    b.serve(create_web_app(s, ApiClient(s)), PORT)
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        problems, rows = measure(browser, f"http://127.0.0.1:{PORT}", not args.no_rules)
        browser.close()
    if args.save:
        Path(args.save).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    for line in problems:
        print("FAIL:", line)
    print("layout check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
