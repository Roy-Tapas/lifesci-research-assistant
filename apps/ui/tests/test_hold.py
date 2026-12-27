"""A question sent before the human check finishes is held, then sent or timed out (ADR 0019).

The hold's decision logic (`lsMakeHold`) runs in Node with fake timers; skipped where Node is not
installed. The page tests check that the logic is wired to the send button in production only."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr
from ui.settings import UiSettings
from ui.turnstile import TEST_SECRET_PASS, TEST_SITE_KEY_PASS
from ui.web import (
    _HOLD_JS,
    HOLD_TIMEOUT_MS,
    HOLD_TIMEOUT_TEXT,
    HOLD_WAIT_TEXT,
    head_html,
)

NODE = shutil.which("node")


def production() -> UiSettings:
    return UiSettings(
        local_mode=False,
        assertion_key=SecretStr("a" * 40),
        cookie_secret=SecretStr("s" * 40),
        turnstile_site_key=TEST_SITE_KEY_PASS,
        turnstile_secret=SecretStr(TEST_SECRET_PASS),
    )


def scripts(html: str) -> str:
    return "\n".join(re.findall(r"<script>(.*?)</script>", html, re.DOTALL))


# A scenario runs `steps` against the hold with fake timers and prints the log as JSON.
DRIVER = """
var window = {};
%(hold)s
var log = [], timers = {}, nextId = 1, now = 0;
var hold = window.lsMakeHold({
  show: function (t, k) { log.push(['show', t, k || null]); },
  send: function () { log.push(['send']); },
  setTimer: function (f, ms) { var id = nextId++; timers[id] = [now + ms, f]; return id; },
  clearTimer: function (id) { delete timers[id]; },
  waitText: 'WAIT', timeoutText: 'LATE', timeoutMs: 1000
});
function advance(ms) {
  now += ms;
  Object.keys(timers).forEach(function (id) {
    if (timers[id] && timers[id][0] <= now) { var f = timers[id][1]; delete timers[id]; f(); }
  });
}
function press() { var ok = hold.allow(); log.push(['allow', ok]); }
%(steps)s
console.log(JSON.stringify(log));
"""


def run(steps: str) -> list[list[object]]:
    if NODE is None:
        pytest.skip("node is not installed")
    out = subprocess.run(
        [NODE, "-e", DRIVER % {"hold": _HOLD_JS, "steps": steps}],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)  # type: ignore[no-any-return]


def test_a_question_before_the_check_is_held_with_the_waiting_message() -> None:
    log = run("press();")
    assert log == [["show", "WAIT", "wait"], ["allow", False]]


def test_the_held_question_is_sent_when_the_check_passes_and_only_once() -> None:
    log = run("press(); press(); advance(300); hold.passed(); hold.passed();")
    assert log.count(["send"]) == 1
    assert log.count(["show", "WAIT", "wait"]) == 1  # a second press does not stack a wait
    assert log[-3:] == [["show", None, None], ["send"], ["show", None, None]]


def test_after_the_check_a_question_goes_straight_through() -> None:
    log = run("hold.passed(); press();")
    assert ["send"] not in log and log[-1] == ["allow", True]


def test_a_check_that_passes_with_no_question_waiting_sends_nothing() -> None:
    assert ["send"] not in run("hold.passed();")


def test_the_wait_times_out_with_a_clear_message_and_a_late_pass_sends_nothing() -> None:
    log = run("press(); advance(999); advance(2); hold.passed();")
    assert ["show", "LATE", "error"] in log
    assert ["send"] not in log  # the visitor was told it timed out: no surprise send later


def test_a_press_after_a_timeout_holds_again() -> None:
    log = run("press(); advance(1001); press(); advance(500); hold.passed();")
    assert log.count(["show", "WAIT", "wait"]) == 2 and log.count(["send"]) == 1


def test_a_passed_check_cancels_the_timer() -> None:
    log = run("press(); hold.passed(); advance(5000);")
    assert ["show", "LATE", "error"] not in log


def test_a_failed_check_ends_the_wait_and_blocks_sending() -> None:
    log = run("press(); hold.failed(); advance(5000); press();")
    assert ["send"] not in log and ["show", "LATE", "error"] not in log
    assert log[-1] == ["allow", False]


def test_production_page_holds_the_send_button_before_the_widget_check() -> None:
    page = head_html(production())
    assert "lsMakeHold" in page and "ls-human-wait" in page
    assert "'click'" in page and "stopImmediatePropagation" in page
    assert "#ls-composer .submit-button" in page
    assert json.dumps(HOLD_WAIT_TEXT) in page and json.dumps(HOLD_TIMEOUT_TEXT) in page
    assert f"timeoutMs: {HOLD_TIMEOUT_MS}" in page
    for placeholder in ("__SITE_KEY__", "__WAIT_TEXT__", "__TIMEOUT_TEXT__", "__TIMEOUT_MS__"):
        assert placeholder not in page


def test_the_waiting_text_is_the_one_visitors_are_told_to_expect() -> None:
    assert HOLD_WAIT_TEXT == "Checking you're a person\u2026"
    assert "Reload the page" in HOLD_TIMEOUT_TEXT and "still in the box" in HOLD_TIMEOUT_TEXT
    assert 5_000 <= HOLD_TIMEOUT_MS <= 60_000


def test_local_mode_has_no_hold() -> None:
    assert "lsMakeHold" not in head_html(UiSettings())


def test_the_whole_production_script_parses(tmp_path: Path) -> None:
    if NODE is None:
        pytest.skip("node is not installed")
    file = tmp_path / "page.js"
    file.write_text(scripts(head_html(production())), encoding="utf-8")
    done = subprocess.run([NODE, "--check", str(file)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
