"""The human check after a pass or a recruiter link, and the layout settings of this release.

The check script runs in Node against a fake page (fake fetch, fake Turnstile); skipped where Node
is not installed. The server-side check, the 24-hour cookie and all limits are not touched here:
their tests are in test_web.py and test_identity.py."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr
from ui import app, messages, render
from ui.settings import UiSettings
from ui.turnstile import TEST_SECRET_PASS, TEST_SITE_KEY_PASS
from ui.web import _HOLD_JS, _PAGE_STYLE, _REDEEM_JS, head_html, turnstile_script

NODE = shutil.which("node")
KEY = "0123456789abcdef0123456789abcdef0123.abcdefghijklmnopqrstuvwxyz0123"


def production() -> UiSettings:
    return UiSettings(
        local_mode=False,
        assertion_key=SecretStr("a" * 40),
        cookie_secret=SecretStr("s" * 40),
        turnstile_site_key=TEST_SITE_KEY_PASS,
        turnstile_secret=SecretStr(TEST_SECRET_PASS),
    )


# A fake page. fetch() answers from `routes`; /ui/redeem stays pending until redeemNow() is called.
DRIVER = """
var log = [];
var timers = [];
var window = {setTimeout: setTimeout};
var location = {hash: %(hash)s, pathname: '/', search: ''};
var history = {replaceState: function () { log.push('replaceState'); }};
var redeemResolve = null;
function redeemNow() { redeemResolve({ok: true, json: function () { return Promise.resolve({ok: true}); }}); }
function reply(body, ok) { return Promise.resolve({ok: ok !== false, status: 200, json: function () { return Promise.resolve(body); }}); }
var state = %(state)s;
function fetch(url, opts) {
  log.push('fetch ' + url);
  if (url === '/ui/redeem') return new Promise(function (r) { redeemResolve = r; });
  if (url === '/ui/state') return reply(state);
  if (url === '/ui/human') return reply({ok: true});
  throw new Error('unexpected ' + url);
}
function el(tag) {
  var e = {tag: tag, style: {}, className: '', removed: false, children: [],
    setAttribute: function () {}, appendChild: function (c) { this.children.push(c); },
    remove: function () { this.removed = true; log.push('removed ' + (this.className || this.id || this.tag)); }};
  return e;
}
var byId = {};
var document = {readyState: 'complete', addEventListener: function () {},
  getElementById: function (id) { var e = byId[id]; return e && !e.removed ? e : null; },
  createElement: function (t) { var e = el(t); if (t === 'script') setTimeout(function () { e.onload && e.onload(); }, 0); return e; },
  querySelector: function () { return null; },
  head: {appendChild: function (s) { log.push('script loaded'); }},
  body: {appendChild: function (e) { if (e.id) byId[e.id] = e; }}};
var turnstileCallbacks = null;
var turnstile = {
  render: function (box, opts) { log.push('render ' + box.className); turnstileCallbacks = opts; return 7; },
  remove: function (id) { log.push('turnstile.remove ' + id); }
};
window.turnstile = turnstile;
%(scripts)s
%(steps)s
setTimeout(function () { console.log(JSON.stringify(log)); }, 50);
"""


def run(steps: str, *, hash_: str = "", state: dict[str, bool] | None = None) -> list[str]:
    if NODE is None:
        pytest.skip("node is not installed")
    scripts = _REDEEM_JS + _HOLD_JS + turnstile_script(production())
    code = DRIVER % {
        "hash": json.dumps(hash_),
        "state": json.dumps(state or {"human": False, "link": False}),
        "scripts": scripts,
        "steps": steps,
    }
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)  # type: ignore[no-any-return]


# --- bug 1: after the check passes, the widget and its box go -------------------------------------


def test_after_a_pass_the_widget_and_its_box_are_removed() -> None:
    log = run("setTimeout(function () { turnstileCallbacks.callback('tok'); }, 10);")
    assert "render ls-human-box" in log
    assert log.index("fetch /ui/human") < log.index("turnstile.remove 7")
    assert "removed ls-human-box" in log


def test_a_token_that_expires_after_a_pass_cannot_start_a_new_check() -> None:
    steps = """
    setTimeout(function () { turnstileCallbacks.callback('tok'); }, 10);
    setTimeout(function () { turnstileCallbacks['timeout-callback'](); turnstileCallbacks['error-callback']('x'); }, 30);
    setTimeout(function () { log.push('error shown: ' + !!document.getElementById('ls-human-error')); }, 40);
    """
    log = run(steps)
    assert "error shown: false" in log
    assert log.count("fetch /ui/human") == 1


def test_a_failed_check_still_shows_its_error() -> None:
    steps = """
    setTimeout(function () { turnstileCallbacks['error-callback']('boom'); }, 10);
    setTimeout(function () { log.push('error shown: ' + !!document.getElementById('ls-human-error')); }, 20);
    """
    assert "error shown: true" in run(steps)


# --- bug 2: a recruiter link is redeemed before /ui/state is read ---------------------------------


def test_with_a_link_in_the_address_state_is_read_only_after_redeem_finishes() -> None:
    steps = """
    setTimeout(function () { log.push('before redeem finished'); redeemNow(); }, 20);
    """
    log = run(steps, hash_="#k=" + KEY, state={"human": False, "link": True})
    assert log.index("fetch /ui/redeem") < log.index("before redeem finished") < log.index("fetch /ui/state")
    assert "render ls-human-box" not in log  # the link visitor never sees the check


def test_without_a_link_state_is_read_at_once() -> None:
    log = run("")
    assert log.index("fetch /ui/state") >= 0 and "fetch /ui/redeem" not in log
    assert "render ls-human-box" in log


def test_a_failed_redeem_does_not_block_the_check() -> None:
    steps = "setTimeout(function () { redeemResolve({ok: false, json: function () { return Promise.resolve({}); }}); }, 10);"
    log = run(steps, hash_="#k=" + KEY, state={"human": False, "link": False})
    assert "render ls-human-box" in log


def test_the_server_side_check_and_cookie_are_unchanged() -> None:
    from ui import web

    source = Path(web.__file__).read_text(encoding="utf-8")
    assert "verifier.verify(token)" in source and "identity.human_cookie(visitor.visitor_id)" in source
    assert "interaction-only" in turnstile_script(production())


# --- where the check box sits ---------------------------------------------------------------------


def test_the_check_box_and_its_notes_sit_top_left_clear_of_the_bottom_and_the_panel() -> None:
    css = _PAGE_STYLE
    assert ".ls-human-box { top: calc(var(--ls-header) + 56px)" in css
    assert "left: 24px" in css and "bottom:" not in css.split(".ls-human-box")[1].split("</style>")[0].split("ls-pending")[0]
    script = turnstile_script(production())
    assert "bottom:16px" not in script and "right:16px" not in script


# --- release layout settings ----------------------------------------------------------------------


def contrast(a: str, b: str) -> float:
    def lum(c: str) -> float:
        out = []
        for i in (1, 3, 5):
            v = int(c[i : i + 2], 16) / 255
            out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r" \{\s*([^}]*)\}", app.CSS)
    assert match, selector
    return match.group(1)


def test_notice_and_panel_line_are_12px_same_orange_no_opacity_and_readable() -> None:
    notice = rule(".ls-about-line")
    assert "font-size: 12px" in notice and f"color: {app.NOTICE_ORANGE}" in notice
    assert "opacity" not in notice
    panel = rule("#ls-about, #ls-about p, #ls-about .prose, #ls-about .md")
    assert "font-size: 12px" in panel and f"color: {app.NOTICE_ORANGE}" in panel and "opacity: 1" in panel
    for selector in ("#ls-about", "#ls-about p"):
        assert f"color: {app.NOTICE_ORANGE_DARK}" in rule(f".dark {selector}")
    assert contrast(app.NOTICE_ORANGE, "#FFFFFF") >= 4.5
    assert contrast(app.NOTICE_ORANGE, "#F9FAFB") >= 4.5
    assert contrast(app.NOTICE_ORANGE_DARK, "#0B0F19") >= 4.5


def test_side_panel_is_310_wide_with_14px_wrapping_text() -> None:
    assert app.SIDEBAR_WIDTH == 310 and "--ls-side-pad: 310px" in app.CSS
    side = rule("#ls-side, #ls-side *")
    assert "font-size: 14px" in side and "overflow-wrap: anywhere" in side
    assert "pre-wrap" in rule("#ls-side pre, #ls-side code")
    assert "overflow-x: hidden" in rule(".sidebar .sidebar-content, #ls-side")


def test_border_is_one_light_blue_pixel() -> None:
    assert (app.BORDER_PX, app.BORDER_COLOR) == (1, "#93C5FD")
    assert "border: 1px solid #93C5FD" in app.CSS


def test_the_counter_shares_the_notice_row_and_the_box_starts_one_line_high() -> None:
    bar = rule("#ls-bar")
    assert "display: grid" in bar and "minmax(0, 1fr) auto" in bar
    counter = rule("#ls-count, #ls-count p, #ls-count .prose")
    assert "font-size: 12px" in counter and "opacity: 1" in counter
    assert "text-align: right" in rule("#ls-bar > #ls-count") or "text-align: right" in app.CSS
    assert "padding: 0 0 6px" in rule(".ls-footer-links")  # the links sit about 4px above the border


def test_the_visible_name_is_research_assistant_and_nothing_else_was_renamed() -> None:
    assert render.APP_NAME == "LifeSci Research Assistant"
    assert "LifeSci Research Assistant" in render.header_html()
    assert "Intelligence" not in render.header_html()
    assert "Intelligence" not in messages.about_details(messages.Context(), cloudflare=True)
    assert "Intelligence" not in head_html(production())


def test_the_hold_note_and_error_are_classed_so_the_page_style_places_them() -> None:
    script = turnstile_script(production())
    assert script.count("ls-human-note") == 2
