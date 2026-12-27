"""The question's stand-in on the page (ui.web._PENDING_*): it shows at once, shows progress, and a
wait always ends with words. The decision logic runs in Node with fake timers (skipped where Node
is not installed); the rest checks how it is wired into the page."""

import json
import re
import shutil
import subprocess

import pytest
from pydantic import SecretStr
from ui import web
from ui.settings import UiSettings
from ui.turnstile import TEST_SECRET_PASS, TEST_SITE_KEY_PASS

NODE = shutil.which("node")

DRIVER = """
var window = {};
%(logic)s
var log = [], timers = {}, nextId = 1, now = 0, busy = false;
var p = window.lsMakePending({
  sendingText: 'SEND', firstText: 'LOST', totalText: 'LONG', firstMs: 20000, totalMs: 215000,
  now: function () { return now; },
  setTimer: function (f, ms) { var id = nextId++; timers[id] = [now + ms, f]; return id; },
  clearTimer: function (id) { delete timers[id]; },
  busy: function () { return busy; },
  echo: function (q) { log.push(['echo', q]); },
  progress: function (t) { log.push(['progress', t]); },
  lost: function (t) { log.push(['lost', t]); },
  clear: function () { log.push(['clear']); }
});
function advance(ms) {
  var end = now + ms;
  for (;;) {
    var next = null;
    Object.keys(timers).forEach(function (id) { if (timers[id][0] <= end && (next === null || timers[id][0] < timers[next][0])) next = id; });
    if (next === null) break;
    var t = timers[next]; delete timers[next]; now = t[0]; t[1]();
  }
  now = end;
}
%(steps)s
console.log(JSON.stringify(log));
"""


def run(steps: str) -> list[list[object]]:
    if NODE is None:
        pytest.skip("node is not installed")
    out = subprocess.run(
        [NODE, "-e", DRIVER % {"logic": web._PENDING_LOGIC_JS, "steps": steps}],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)  # type: ignore[no-any-return]


def test_the_question_and_a_progress_line_show_at_once() -> None:
    log = run("p.sent('How much weight?');")
    assert log == [["echo", "How much weight?"], ["progress", "SEND 0 s"]]


def test_progress_counts_the_seconds_while_waiting() -> None:
    log = run("p.sent('q'); advance(3000);")
    assert [e for e in log if e[0] == "progress"] == [
        ["progress", "SEND 0 s"],
        ["progress", "SEND 1 s"],
        ["progress", "SEND 2 s"],
        ["progress", "SEND 3 s"],
    ]


def test_the_servers_first_update_removes_the_stand_ins_and_stops_the_clock() -> None:
    log = run("p.sent('q'); advance(1500); p.started(); advance(60000);")
    assert log[-1] == ["clear"] and not any(e[0] == "lost" for e in log)
    assert [e for e in log if e[0] == "progress"][-1] == ["progress", "SEND 1 s"]


def test_no_update_in_twenty_seconds_ends_with_the_lost_message() -> None:
    """The incident: the question went, the server ran it, and nothing ever came back."""
    log = run("p.sent('q'); advance(19999); advance(1);")
    assert log[-1] == ["lost", "LOST"]
    log2 = run("p.sent('q'); advance(100000);")
    assert [e for e in log2 if e[0] == "lost"] == [["lost", "LOST"]]  # once, not repeatedly
    assert len([e for e in log2 if e[0] == "progress"]) == 20  # 0..19 s, then it stopped


def test_a_run_that_never_finishes_ends_with_the_long_wait_message() -> None:
    log = run("p.sent('q'); advance(2000); busy = true; p.started(); advance(300000);")
    assert log[-1] == ["lost", "LONG"]


def test_a_finished_run_leaves_no_message_behind() -> None:
    log = run("p.sent('q'); p.started(); advance(5000); p.finished(); advance(400000);")
    assert not any(e[0] == "lost" for e in log) and log[-1] == ["clear"]


def test_the_long_wait_message_is_not_shown_for_an_answer_that_is_already_in() -> None:
    """The box came back on without the page seeing the change: do not call it a long wait."""
    log = run("p.sent('q'); p.started(); advance(5000); busy = false; advance(300000);")
    assert not any(e[0] == "lost" for e in log)


def test_a_late_update_after_the_lost_message_takes_the_message_away() -> None:
    log = run("p.sent('q'); advance(25000); p.started();")
    assert log[-2:] == [["lost", "LOST"], ["clear"]]


def test_a_second_question_starts_a_new_wait() -> None:
    log = run("p.sent('a'); advance(25000); p.sent('b'); advance(1000);")
    assert ["echo", "b"] in log and log[-1] == ["progress", "SEND 1 s"]


def test_updates_while_idle_do_nothing() -> None:
    assert run("p.started(); p.finished(); advance(500000);") == []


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


@pytest.mark.parametrize("settings", [UiSettings(), production()], ids=["local", "production"])
def test_the_pending_script_is_on_the_page_and_runs_after_the_hold(settings: UiSettings) -> None:
    code = scripts(web.head_html(settings))
    assert "window.lsMakePending" in code and "window.__lsPending" in code
    assert code.index("window.lsMakePending") > code.index("lsMakeHold") if settings.local_mode is False else True
    # the pending click listener is registered last, so a held question never gets a stand-in
    assert code.rindex("addEventListener('click'") > code.index("hold.allow()") if not settings.local_mode else True


def test_the_page_texts_are_fixed_words_and_the_limits_are_in_order() -> None:
    assert "__" not in scripts(web.head_html(UiSettings())).replace("__lsPending", "")
    assert web.PENDING_FIRST_MS < web.PENDING_TOTAL_MS < 300_000
    from ui.app import RUN_DEADLINE

    assert RUN_DEADLINE * 1000 < web.PENDING_TOTAL_MS  # the server's own message wins when it is alive
    assert "reload this page in a minute" in web.PENDING_FIRST_TEXT
    assert "reload this page in a minute" in web.PENDING_TOTAL_TEXT
