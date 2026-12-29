"""The UI service: Gradio mounted in a small FastAPI app that sets the visitor cookie (ADR 0019).

Gradio alone cannot set cookies. This app adds: the signed visitor cookie on the page load, the
Turnstile check (`POST /ui/human`), recruiter-link redemption (`POST /ui/redeem`), security headers,
and a request-size limit. The UI never touches the database or the model: it asks the API.

Logging: nothing here logs a URL, a cookie, a key, a token, a question or an address, and the
server runs with its access log off (see main).
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

import gradio as gr
import uvicorn
from core.logs import configure_logging
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError

from ui import messages
from ui.app import CSS, INNER_DVH, NARROW_JS, PHONE_HEADER_PX, build_ui
from ui.client import ApiClient, ApiFailure
from ui.identity import (
    LINK_COOKIE,
    CookieSpec,
    RateLimiter,
    VisitorIdentity,
    client_ip,
    network_hash,
)
from ui.settings import UiSettings, load_ui_settings
from ui.turnstile import CloudflareVerifier, HumanVerifier

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

log = logging.getLogger("ui.web")

MAX_BODY = 4096
# Any request to the page itself (Gradio's queue calls carry the question and the chat shown so far).
# A question is 2000 characters; the chat of one day is a few tens of kilobytes.
MAX_REQUEST_BODY = 512 * 1024
# The page has no file input, but Gradio mounts upload routes anyway: an anonymous visitor could
# fill the instance's (in-memory, on Cloud Run) disk through them. They are closed.
BLOCKED_PREFIXES = ("/gradio_api/upload", "/upload")
LINK_KEY = re.compile(r"^[0-9a-f-]{36}\.[A-Za-z0-9_-]{20,128}$")
# New visitor cookies, redemptions and Turnstile checks per network (ADR 0019: rate limit on
# issuing cookies). Per UI instance, in memory.
COOKIES_PER_HOUR = 30
ATTEMPTS_PER_MINUTE = 12


class RedeemBody(BaseModel):
    key: str = Field(max_length=300)


class HumanBody(BaseModel):
    token: str = Field(max_length=2048)


def csp(settings: UiSettings) -> str | None:
    """Content security policy. Production only; Cloudflare's script and frame are allowed for
    Turnstile. Gradio needs inline and eval'd script, so those stay (confirmed in a browser)."""
    if settings.local_mode:
        return None
    return "; ".join(CSP_DIRECTIVES)


CSP_DIRECTIVES = (
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://challenges.cloudflare.com",
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "frame-src https://challenges.cloudflare.com",
    "worker-src 'self' blob:",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
)


def turnstile_script(settings: UiSettings) -> str:
    """The human-check script with the site key and the hold texts filled in (production only)."""
    return (
        _TURNSTILE_JS.replace(
            "__SITE_KEY__", json.dumps(settings.turnstile_site_key or "")
        )
        .replace("__WAIT_TEXT__", json.dumps(HOLD_WAIT_TEXT))
        .replace("__TIMEOUT_TEXT__", json.dumps(HOLD_TIMEOUT_TEXT))
        .replace("__TIMEOUT_MS__", str(HOLD_TIMEOUT_MS))
    )


def head_html(settings: UiSettings) -> str:
    """Scripts for the page head: redeem a recruiter key from the URL fragment, and show the
    Turnstile widget when this browser has no human check yet. The key never goes in a request
    URL: it is read from the fragment and sent in a POST body, then the address is cleaned."""
    turnstile = "" if settings.local_mode else turnstile_script(settings)
    hold = _HOLD_JS if not settings.local_mode else ""
    # The pending script goes last: its click listener must run after the hold's, which may stop a
    # question that is not allowed to go yet.
    return (
        f"{_PAGE_STYLE}<script>{_PAGE_JS}{_REDEEM_JS}{hold}{turnstile}{_pending_js()}</script>"
    )


# Gradio nests the rules of the css option under its own container, which cannot reach :root or
# body.
# On a phone the open side panel covers the page, so the page keeps no space for it.
_PAGE_STYLE = (
    "<style>@media (max-width: 900px) { html:root { --ls-side-pad: 0px; } }"
    f"@media (max-width: 600px) {{ html:root {{ --ls-header: {PHONE_HEADER_PX}px; }} }}"
    # The page is exactly as tall as the part of the screen the visitor can see. On a phone 100vh is
    # the height with the browser's own bars hidden, so a page that used it ran under the bottom
    # bar and its last line was cut off; 100dvh follows the bars. This rule must live here: Gradio
    # scopes the css option and silently drops an @supports block there.
    f"@supports (height: 100dvh) {{ html:root {{ --ls-inner: {INNER_DVH}; }} }}"
    # while the panel is closed its toggle sits over the header's right end: leave room for it
    "body:has(.sidebar:not(.open)) #ls-header .ls-bar-inner { padding-right: 56px !important; }"
    # on a phone the title row keeps more room for the (larger) button
    "@media (max-width: 600px) { body:has(.sidebar:not(.open)) #ls-header .ls-bar-inner { padding-right: 60px !important; } }"
    # The human check (Cloudflare's box, 300x65, shown only when it needs a click) and its two notes
    # stack at the top left of the chat area: below the header and the allowance line, away from the
    # question box and links at the bottom and from the side panel on the right.
    ".ls-human-box, .ls-human-note { position: fixed; left: 24px; max-width: min(360px, calc(100vw - 48px)); }"
    ".ls-human-box { top: calc(var(--ls-header) + 56px); z-index: 99999; }"
    ".ls-human-note { top: calc(var(--ls-header) + 130px); z-index: 99998; }"
    # the question and progress line the page shows before the server's first update (see
    # _PENDING_DOM_JS); the note is gray 7:1 on white and 9:1 in the dark theme
    ".ls-pending { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; padding: 8px 12px; }"
    ".ls-pending-q { max-width: 80%; padding: 8px 12px; border-radius: 12px; white-space: pre-wrap;"
    " overflow-wrap: anywhere; background: var(--color-accent-soft, #dbeafe); color: var(--body-text-color, #1f2937); }"
    ".ls-pending-note { align-self: stretch; text-align: right; font-size: 13px; color: #595959; }"
    ".dark .ls-pending-note { color: #b8bec6; }"
    ".ls-pending-note[data-urgent] { text-align: left; font-size: 14px; padding: 8px 12px; border-radius: 8px;"
    " border: 1px solid #d9543a; background: #fff3f0; color: #7a1f0e; }"
    ".bubble-wrap:has(.ls-pending) .placeholder-content { display: none; }"
    "#ls-status .md:has(.ls-pending-status) > :not(.ls-pending-status) { display: none; }"
    ".ls-pending-status[data-urgent] { font-weight: 600; }</style>"
)


# Small behaviours of the page: reset times in the visitor's own time zone, Enter sends and
# Shift+Enter starts a new line, and the status panel follows the newest line.
_PAGE_JS = """
(function () {
  // A browser too old for dvh (before 2022): size the page from the visible window instead.
  if (!(window.CSS && CSS.supports && CSS.supports('height', '100dvh'))) {
    var fit = function () {
      document.documentElement.style.setProperty('--ls-inner', (window.innerHeight - 18) + 'px');
    };
    fit();
    window.addEventListener('resize', fit);
  }
  var zone = '';
  try { zone = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}
  function localise(root) {
    root.querySelectorAll('time.ls-time:not([data-local])').forEach(function (el) {
      var d = new Date(el.getAttribute('datetime'));
      if (isNaN(d.getTime())) return;
      el.textContent = d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
      el.setAttribute('data-local', '1');
    });
    root.querySelectorAll('.ls-tz:not([data-local])').forEach(function (el) {
      if (zone) { el.textContent = zone; el.setAttribute('data-local', '1'); }
    });
  }
  function follow() {
    var status = document.getElementById('ls-status');
    if (!status) return;
    // Scroll the panel itself, top to bottom only. scrollIntoView would also slide a closed
    // panel's page sideways on a phone.
    for (var el = status.parentElement; el; el = el.parentElement) {
      var overflow = getComputedStyle(el).overflowY;
      if ((overflow === 'auto' || overflow === 'scroll') && el.scrollHeight > el.clientHeight) {
        el.scrollTop = el.scrollHeight;
        break;
      }
    }
  }
  var observer = new MutationObserver(function (muts) {
    localise(document);
    for (var i = 0; i < muts.length; i++) {
      var t = muts[i].target;
      if (t && t.nodeType === 1 && t.closest && t.closest('#ls-status')) { follow(); break; }
      if (t && t.nodeType === 3 && t.parentElement && t.parentElement.closest('#ls-status')) { follow(); break; }
    }
  });
  function start() {
    observer.observe(document.body, {childList: true, subtree: true, characterData: true});
    localise(document);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
  document.addEventListener('keydown', function (e) {
    var t = e.target;
    if (!(t instanceof HTMLTextAreaElement) || !t.closest('#ls-composer')) return;
    if (e.key !== 'Enter' || e.isComposing) return;
    e.stopPropagation();  // Gradio would send on Shift+Enter: keep it a plain new line
    if (e.shiftKey) return;
    e.preventDefault();
    var send = document.querySelector('#ls-composer .submit-button');
    if (send && !send.disabled && !t.disabled && t.value.trim()) send.click();
  }, true);
  // "About this demo": a button that opens and closes its text (aria-expanded says which). Escape or a
  // click elsewhere closes it. Delegated, so it keeps working when the page rewrites the notice.
  function setAbout(open, refocus) {
    var b = document.querySelector('.ls-about-btn');
    var body = document.getElementById('ls-about-body');
    if (!b || !body) return;
    b.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      // Float the text just above the question box, as wide as the box, so it covers the chat and
      // never the box or the send button. An ancestor of the page may be the containing block of a
      // fixed element, so the position is measured after it is set and corrected by the difference.
      var box = document.getElementById('ls-composer');
      body.removeAttribute('hidden');
      if (box) {
        var br = box.getBoundingClientRect();
        body.style.left = br.left + 'px';
        body.style.width = br.width + 'px';
        body.style.bottom = (window.innerHeight - br.top + 6) + 'px';
        var at = body.getBoundingClientRect();
        body.style.left = (br.left + (br.left - at.left)) + 'px';
        body.style.bottom = ((window.innerHeight - br.top + 6) + (at.bottom - (br.top - 6))) + 'px';
      }
    } else {
      body.setAttribute('hidden', '');
    }
    if (!open && refocus) b.focus();
  }
  window.addEventListener('resize', function () { setAbout(false, false); });
  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!(t instanceof Element)) return;
    var b = t.closest('.ls-about-btn');
    if (b) { setAbout(b.getAttribute('aria-expanded') !== 'true', false); return; }
    if (!t.closest('#ls-about-body')) setAbout(false, false);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    var b = document.querySelector('.ls-about-btn');
    if (b && b.getAttribute('aria-expanded') === 'true') setAbout(false, true);
  });
  // Gradio itself sends on Shift+Enter, from a keypress handler: keep that a plain new line.
  document.addEventListener('keypress', function (e) {
    var t = e.target;
    if (t instanceof HTMLTextAreaElement && t.closest('#ls-composer') && e.key === 'Enter') {
      e.stopPropagation();
    }
  }, true);
})();
"""


_REDEEM_JS = """
(function () {
  // window.lsRedeemed settles when the link has been redeemed (or at once when the address has no
  // link). The human check waits for it, so /ui/state is read only after the link cookie is set.
  window.lsRedeemed = Promise.resolve();
  var m = /^#k=([0-9a-f-]{36}\\.[A-Za-z0-9_-]{20,128})$/.exec(location.hash);
  if (!m) return;
  var clean = location.pathname + location.search;
  window.lsRedeemed = fetch('/ui/redeem', {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({key: m[1]})})
    .catch(function () {}).then(function () { history.replaceState(null, '', clean); });
})();
"""

# A question sent before the human check has finished is held, not refused: the page shows
# "Checking you're a personâ€¦" and sends it when the check completes, or says clearly that it ran
# out of time. The decision logic is separate from the page so a test can run it on its own; the
# server checks the human claim again on every question, so this is only for the visitor's sake.
HOLD_TIMEOUT_MS = 25000
HOLD_WAIT_TEXT = "Checking you're a person\u2026"
HOLD_TIMEOUT_TEXT = (
    "We couldn\u2019t confirm you\u2019re a person in time. Reload the page and try again. "
    "Your question is still in the box."
)
_HOLD_JS = """
window.lsMakeHold = function (o) {
  var state = 'checking';  // 'checking' | 'yes' | 'failed'
  var timer = null;
  var waiting = false;
  function stop() {
    if (timer !== null) { o.clearTimer(timer); timer = null; }
    waiting = false;
  }
  return {
    // The send button was pressed: may the question go now?
    allow: function () {
      if (state === 'yes') return true;
      if (state === 'failed') return false;  // the page already shows why
      if (!waiting) {
        waiting = true;
        o.show(o.waitText, 'wait');
        timer = o.setTimer(function () {
          timer = null;
          waiting = false;  // a later press holds again with a fresh timer
          o.show(o.timeoutText, 'error');
        }, o.timeoutMs);
      }
      return false;
    },
    // The check finished well: send a held question at once.
    passed: function () {
      var held = waiting;
      state = 'yes';
      stop();
      o.show(null);
      if (held) o.send();
    },
    // The check cannot finish: end the wait; the page shows the reason (see fail below).
    failed: function () {
      state = 'failed';
      stop();
      o.show(null);
    }
  };
};
"""

# A question must show at once and a wait must end (the incident of 26 December 2026: a question
# whose answer stream never reached the page left every panel loading, the question out of the
# chat and Status on "Nothing running", with no end). Gradio only shows the question when the
# server's first update arrives, so the page does not wait for it: on send it puts the question in
# the chat and a progress line in Status itself, and removes both when the server's update comes.
# If no update comes within PENDING_FIRST_MS, or the answer is not in within PENDING_TOTAL_MS, it
# says so in words. The decision logic is separate from the page so a test can run it on its own.
PENDING_FIRST_MS = 20000
# Longer than the page handler's own limit (ui.app.RUN_DEADLINE, 200 s), so the server's message
# wins when the server is alive; below Cloud Run's 300 s request limit.
PENDING_TOTAL_MS = 215000
PENDING_SENDING = "Sending your question\u2026"
PENDING_FIRST_TEXT = (
    "We lost the connection to your question. It may still be running: reload this page in a "
    "minute and the answer will be here if it finished."
)
PENDING_TOTAL_TEXT = (
    "This is taking longer than expected, so the page stopped waiting. Your question may still "
    "finish: reload this page in a minute and the answer will be here if it did."
)
_PENDING_LOGIC_JS = """
window.lsMakePending = function (o) {
  var state = 'idle';  // 'idle' | 'sent' | 'running' | 'lost'
  var t0 = 0, tickTimer = null, firstTimer = null, totalTimer = null;
  function cancel(id) { if (id !== null) o.clearTimer(id); return null; }
  function stop() { tickTimer = cancel(tickTimer); firstTimer = cancel(firstTimer); totalTimer = cancel(totalTimer); }
  function seconds() { return Math.floor((o.now() - t0) / 1000); }
  function tick() {
    tickTimer = o.setTimer(function () {
      tickTimer = null;
      if (state !== 'sent') return;
      o.progress(o.sendingText + ' ' + seconds() + ' s');
      tick();
    }, 1000);
  }
  function lose(text) { stop(); state = 'lost'; o.lost(text); }
  return {
    state: function () { return state; },
    // The send button was pressed with a question that may go now.
    sent: function (question) {
      stop();
      state = 'sent';
      t0 = o.now();
      o.echo(question);
      o.progress(o.sendingText + ' 0 s');
      tick();
      firstTimer = o.setTimer(function () { firstTimer = null; lose(o.firstText); }, o.firstMs);
      totalTimer = o.setTimer(function () {
        totalTimer = null;
        if (state === 'running' && !o.busy()) { state = 'idle'; stop(); o.clear(); return; }
        lose(o.totalText);
      }, o.totalMs);
    },
    // The server's first update arrived (the page switched the box off): drop the stand-ins.
    started: function () {
      if (state === 'idle' || state === 'running') return;
      firstTimer = cancel(firstTimer);
      tickTimer = cancel(tickTimer);
      state = 'running';
      o.clear();
    },
    // The box is back on: the answer, or an error message, is in.
    finished: function () {
      if (state === 'idle') return;
      stop();
      state = 'idle';
      o.clear();
    }
  };
};
"""
_PENDING_DOM_JS = """
(function () {
  var echo = null, note = null, statusLine = null;
  function chatWrap() { return document.querySelector('#ls-chat .bubble-wrap'); }
  function box() { return document.querySelector('#ls-composer textarea'); }
  function make(tag, cls, text) {
    var el = document.createElement(tag);
    el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  // The question and the note are the visitor's own text and fixed words: set as text, never HTML.
  function ensureEcho(question) {
    var wrap = chatWrap();
    if (!wrap) return false;
    if (!echo || !echo.isConnected) {
      echo = make('div', 'ls-pending');
      wrap.appendChild(echo);
    }
    echo.textContent = '';
    if (question) echo.appendChild(make('div', 'ls-pending-q', question));
    note = make('div', 'ls-pending-note');
    echo.appendChild(note);
    // Scroll the chat's own scroller, top to bottom only (scrollIntoView could slide a phone's page).
    for (var el = echo.parentElement; el; el = el.parentElement) {
      var overflow = getComputedStyle(el).overflowY;
      if ((overflow === 'auto' || overflow === 'scroll') && el.scrollHeight > el.clientHeight) {
        el.scrollTop = el.scrollHeight;
        break;
      }
    }
    return true;
  }
  function setStatus(text, urgent) {
    var md = document.querySelector('#ls-status .md');
    if (!md) return;
    if (!statusLine || !statusLine.isConnected) {
      statusLine = make('p', 'ls-pending-status');
      statusLine.appendChild(document.createElement('em'));
      md.insertBefore(statusLine, md.firstChild);
    }
    statusLine.firstChild.textContent = text;
    if (urgent) statusLine.setAttribute('data-urgent', '1'); else statusLine.removeAttribute('data-urgent');
  }
  function clear() {
    if (echo) { echo.remove(); echo = null; note = null; }
    if (statusLine) { statusLine.remove(); statusLine = null; }
  }
  var pending = window.lsMakePending({
    sendingText: __SENDING__, firstText: __FIRST__, totalText: __TOTAL__,
    firstMs: __FIRST_MS__, totalMs: __TOTAL_MS__,
    now: function () { return Date.now(); },
    setTimer: function (f, ms) { return setTimeout(f, ms); },
    clearTimer: function (id) { clearTimeout(id); },
    busy: function () { var t = box(); return !!(t && t.disabled); },
    echo: function (q) { ensureEcho(q); },
    progress: function (text) { if (note) note.textContent = text; setStatus(text, false); },
    lost: function (text) {
      if (!echo || !echo.isConnected) ensureEcho(null);
      if (note) { note.textContent = text; note.setAttribute('role', 'alert'); note.setAttribute('data-urgent', '1'); }
      setStatus(text, true);
    },
    clear: clear
  });
  window.__lsPending = pending;
  // The send button, after the human-check hold had its say (that listener stops a held question).
  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!(t instanceof Element) || !t.closest('#ls-composer .submit-button')) return;
    var b = t.closest('.submit-button'), ta = box();
    if (!ta || ta.disabled || b.disabled || !ta.value.trim()) return;
    if (pending.state() === 'sent' || pending.state() === 'running') return;
    pending.sent(ta.value.trim());
  }, true);
  // The server's updates, seen from the page: the box going off means its first update arrived, the
  // box coming back means the run is over. A change in the chat that is not our own also counts.
  var wasBusy = false;
  function own(n) { return n.nodeType === 1 && (n.classList.contains('ls-pending') || n.classList.contains('ls-pending-status')); }
  new MutationObserver(function (muts) {
    for (var i = 0; i < muts.length; i++) {
      var m = muts[i];
      if (m.type === 'attributes') {
        var t = m.target;
        if (!(t instanceof HTMLTextAreaElement) || !t.closest('#ls-composer')) continue;
        if (t.disabled && !wasBusy) pending.started();
        if (!t.disabled && wasBusy) pending.finished();
        wasBusy = t.disabled;
      } else if (m.target.nodeType === 1 && m.target.closest && m.target.closest('#ls-chat')) {
        if (m.target.closest('.ls-pending')) continue;
        var nodes = Array.prototype.slice.call(m.addedNodes).concat(Array.prototype.slice.call(m.removedNodes));
        if (nodes.length && nodes.every(own)) continue;
        if (pending.state() === 'sent' && nodes.some(function (n) { return n.nodeType === 1 && n.querySelector && n.querySelector('.message-wrap, .message-row, .message'); })) pending.started();
      }
    }
  }).observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ['disabled']});
})();
"""


def _pending_js() -> str:
    return _PENDING_LOGIC_JS + (
        _PENDING_DOM_JS.replace("__SENDING__", json.dumps(PENDING_SENDING))
        .replace("__FIRST__", json.dumps(PENDING_FIRST_TEXT))
        .replace("__TOTAL__", json.dumps(PENDING_TOTAL_TEXT))
        .replace("__FIRST_MS__", str(PENDING_FIRST_MS))
        .replace("__TOTAL_MS__", str(PENDING_TOTAL_MS))
    )


_TURNSTILE_JS = """
(function () {
  // A visible message when the human check cannot finish, so a failure is never silent. Only fixed
  // words and a short code are shown (the code is what the server logs, too).
  var passed = false, widgetId = null, widgetBox = null;
  function fail(what, code) {
    if (passed) return;  // a pass is final: a later widget event must not undo it
    var el = document.getElementById('ls-human-error');
    if (!el) {
      el = document.createElement('div');
      el.id = 'ls-human-error';
      el.className = 'ls-human-note';
      el.setAttribute('role', 'alert');
      el.style.cssText = 'padding:10px 14px;border-radius:8px;background:#fff3f0;color:#7a1f0e;' +
        'border:1px solid #d9543a;font:14px/1.4 system-ui,sans-serif';
      document.body.appendChild(el);
    }
    hold.failed();
    el.textContent = 'We could not confirm you are a person (' + what + (code ? ': ' + code : '') +
      '). Reload the page to try again. If it keeps happening, the site owner can find this code in the logs.';
  }
  function clearFail() {
    var el = document.getElementById('ls-human-error');
    if (el) el.remove();
  }
  // The held-question note: "Checking you're a person..." while waiting, a plain message on timeout.
  function show(text, kind) {
    var el = document.getElementById('ls-human-wait');
    if (!text) { if (el) el.remove(); return; }
    if (!el) {
      el = document.createElement('div');
      el.id = 'ls-human-wait';
      el.className = 'ls-human-note';
      el.setAttribute('role', 'status');
      document.body.appendChild(el);
    }
    var bad = kind === 'error';
    el.style.cssText = 'padding:10px 14px;border-radius:8px;font:14px/1.4 system-ui,sans-serif;' +
      (bad ? 'background:#fff3f0;color:#7a1f0e;border:1px solid #d9543a'
           : 'background:#eef6f8;color:#0f4c5c;border:1px solid #7fb2bd');
    el.textContent = text;
  }
  function sendHeld() {
    var box = document.querySelector('#ls-composer textarea');
    var button = document.querySelector('#ls-composer .submit-button');
    if (box && button && !button.disabled && !box.disabled && box.value.trim()) button.click();
  }
  var hold = window.lsMakeHold({
    show: show, send: sendHeld,
    setTimer: function (f, ms) { return setTimeout(f, ms); },
    clearTimer: function (id) { clearTimeout(id); },
    waitText: __WAIT_TEXT__, timeoutText: __TIMEOUT_TEXT__, timeoutMs: __TIMEOUT_MS__
  });
  // Capture phase, so this runs before Gradio's own send handler. Enter reaches it too: the page
  // script above turns Enter into a click on this button.
  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!(t instanceof Element) || !t.closest('#ls-composer .submit-button')) return;
    if (!hold.allow()) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  // After a pass the widget and its box go. The 24-hour cookie remembers the pass, and a token that
  // expires later must not start a new check (the widget's timeout would show an error).
  function removeWidget() {
    try { if (widgetId !== null && window.turnstile) window.turnstile.remove(widgetId); } catch (e) {}
    widgetId = null;
    if (widgetBox) { widgetBox.remove(); widgetBox = null; }
  }
  function send(token) {
    fetch('/ui/human', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: token})})
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (b) {
          if (r.ok && b.ok) { clearFail(); passed = true; removeWidget(); hold.passed(); return; }
          var reason = String(b.reason || ('http-' + r.status)).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 40);
          fail('server', reason);
        });
      })
      .catch(function () { fail('network', 'fetch-failed'); });
  }
  function start() {
    // Wait for the recruiter link to be redeemed (it sets the cookie /ui/state reads).
    (window.lsRedeemed || Promise.resolve())
      .then(function () { return fetch('/ui/state', {credentials: 'same-origin'}); })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        if (s.human || s.link) { hold.passed(); return; }
        var s2 = document.createElement('script');
        s2.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
        s2.async = true;
        s2.onerror = function () { fail('widget', 'script-blocked'); };
        s2.onload = function () {
          if (passed) return;
          var box = document.createElement('div');
          box.className = 'ls-human-box';  // placed by the page style: clear of the panel text and the question box
          document.body.appendChild(box);
          widgetBox = box;
          widgetId = turnstile.render(box, {sitekey: __SITE_KEY__, appearance: 'interaction-only',
            callback: send,
            'error-callback': function (code) {
              fail('widget', String(code || 'error').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 40));
              return true;
            },
            'timeout-callback': function () { fail('widget', 'timeout'); }});
        };
        document.head.appendChild(s2);
      }).catch(function () { fail('page', 'state-failed'); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
"""


# Gradio writes the page's own address ("root") into its config from the request's Host header (or
# X-Forwarded-Host). Behind `gcloud run services proxy`, or any proxy that rewrites Host, that is a
# name the browser cannot reach or log in to, so every queue, event-stream and theme request went
# there and the CSP (connect-src 'self') blocked it: "Connection lost", missing styling, "- of 5".
# An empty root makes the browser resolve everything against the address it opened, which is right
# behind a proxy, at the run.app address and in Compose alike. No header is trusted for it.
ROOT_PATHS = frozenset({"/", "/config"})
_ROOT_IN_JSON = re.compile(rb'"root"\s*:\s*"[^"]*"')
_ROOT_IN_PAGE_SCRIPT = re.compile(rb'(const root = )"[^"]*"(;)')


def relative_root(body: bytes) -> bytes:
    """The page or config with Gradio's `root` emptied (everything else unchanged)."""
    body = _ROOT_IN_JSON.sub(b'"root":""', body)
    return _ROOT_IN_PAGE_SCRIPT.sub(rb'\1""\2', body)


class RelativeRootMiddleware:
    """Pure ASGI. Rewrites `root` in the two small responses that carry it (the page and /config).
    It asks for them uncompressed so the text can be edited; every other response, including the
    event streams, passes through untouched and unbuffered."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or scope["path"] not in ROOT_PATHS
        ):
            await self.app(scope, receive, send)
            return
        scope = {
            **scope,
            "headers": [(k, v) for k, v in scope["headers"] if k != b"accept-encoding"],
        }
        start: Message | None = None
        chunks: list[bytes] = []

        async def rewrite(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                kind = dict(message.get("headers", [])).get(b"content-type", b"")
                if message["status"] == 200 and (
                    kind.startswith((b"text/html", b"application/json"))
                ):
                    start = message  # hold it until the body is complete
                    return
                await send(message)
            elif start is not None and message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                body = relative_root(b"".join(chunks))
                headers = [
                    (k, v) for k, v in start["headers"] if k != b"content-length"
                ]
                headers.append((b"content-length", str(len(body)).encode()))
                await send({**start, "headers": headers})
                await send({"type": "http.response.body", "body": body})
            else:
                await send(message)

        await self.app(scope, receive, rewrite)


class BodyTooLargeError(Exception):
    """A request body went past MAX_REQUEST_BODY while it was being read."""


def limited(receive: Receive) -> Receive:
    """`receive` that raises once more than MAX_REQUEST_BODY bytes have arrived."""
    seen = 0

    async def counted() -> Message:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > MAX_REQUEST_BODY:
                raise BodyTooLargeError
        return message

    return counted


class StripQueryMiddleware:
    """Pure ASGI. A page request with a query string ("/?utm_source=x", "/?fbclid=y": shared links
    often carry one) is sent on to the plain address "/".

    Why: with Gradio's `root` emptied (RelativeRootMiddleware), its client builds every request
    address from the whole page address, so "/?utm_source=x" became "/?utm_source=x/gradio_api/queue/
    join": 405, and every panel showed an error. A page script cannot fix it, because Gradio starts
    its first requests before it runs the `head` scripts. The page uses no query string. A browser
    keeps the fragment (a recruiter key, "#k=...") across the redirect."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in ("GET", "HEAD")
            and scope["path"] == "/"
            and scope.get("query_string")
        ):
            # VisitorMiddleware, outside this one, adds no-store and the security headers
            await RedirectResponse("/", status_code=303)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class VisitorMiddleware:
    """Pure ASGI middleware (it does not buffer Gradio's event streams).

    On the page load (GET /) it issues the visitor cookie when the browser has no valid one, at
    most COOKIES_PER_HOUR per network. It adds security headers, and refuses a body over MAX_BODY
    bytes on the /ui/ routes."""

    def __init__(
        self, app: Any, identity: VisitorIdentity, limiter: RateLimiter | None
    ) -> None:
        self.app = app
        self.identity = identity
        self.limiter = limiter
        self.csp = csp(identity.settings)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if scope["path"].startswith(BLOCKED_PREFIXES):
            await Response("Not found", 404)(scope, receive, send)
            return
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_REQUEST_BODY:
            await Response("Request too large", 413)(scope, receive, send)
            return
        extra: list[tuple[bytes, bytes]] = [
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
        ]
        if self.csp:
            extra.append((b"content-security-policy", self.csp.encode()))
        is_page = scope["method"] == "GET" and scope["path"] == "/"
        if is_page:
            extra.append((b"cache-control", b"no-store"))
            if self.identity.read_visitor_id(request.cookies) is None:
                if not self._may_issue(request):
                    await Response("Too many new visitors. Try again later.", 429)(
                        scope, receive, send
                    )
                    return
                _, spec = self.identity.new_visitor_cookie()
                extra.append(
                    (b"set-cookie", self.identity.cookie_header(spec).encode())
                )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), *extra]
            await send(message)

        started = False

        async def tracked(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send_with_headers(message)

        try:
            await self.app(scope, limited(receive), tracked)
        except BodyTooLargeError:
            if not started:  # a body with no Content-Length that kept coming
                await Response("Request too large", 413)(scope, receive, send)

    def _may_issue(self, request: Request) -> bool:
        if self.limiter is None:
            return True
        ip = client_ip(
            request.client.host if request.client else None,
            request.headers.get("x-forwarded-for"),
            self.identity.settings.trusted_proxy_hops,
        )
        key = network_hash(self.identity.settings.cookie_key, ip, self.identity.now())
        return self.limiter.allow(key)


def create_web_app(
    settings: UiSettings,
    client: ApiClient,
    verifier: HumanVerifier | None = None,
    identity: VisitorIdentity | None = None,
) -> FastAPI:
    identity = identity or VisitorIdentity(settings)
    if verifier is None and not settings.local_mode:
        assert settings.turnstile_secret is not None
        verifier = CloudflareVerifier(settings.turnstile_secret.get_secret_value())
    cookies_limiter = RateLimiter(COOKIES_PER_HOUR, 3600)
    attempts_limiter = RateLimiter(ATTEMPTS_PER_MINUTE, 60)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def reply(status: int, body: dict[str, Any], *cookies: CookieSpec) -> JSONResponse:
        response = JSONResponse(body, status_code=status)
        response.headers["cache-control"] = "no-store"
        for spec in cookies:
            response.headers.append("set-cookie", identity.cookie_header(spec))
        return response

    def same_origin(request: Request) -> bool:
        # Browsers set Sec-Fetch-Site themselves and page script cannot change it. It stays right
        # behind a proxy that rewrites Host (`gcloud run services proxy`), where Origin
        # (localhost:8080) never equals Host (the run.app name) and every POST was refused.
        fetch_site = request.headers.get("sec-fetch-site")
        if fetch_site is not None:
            return fetch_site == "same-origin"
        origin = request.headers.get("origin")
        return origin is None or urlsplit(origin).netloc == request.headers.get("host")

    def refuse(event: str, status: int, reason: str) -> JSONResponse:
        """A refusal that says why, by code only (the page shows it; the log keeps just the code)."""
        log.warning(event, extra={"code": reason, "status": status})
        return reply(status, {"ok": False, "reason": reason})

    async def guarded(request: Request, event: str) -> tuple[Any, bytes] | JSONResponse:
        """Common checks for the POST routes: same origin, a valid visitor cookie, a rate limit
        per network, a small body. Returns (visitor, body) or the refusal."""
        if not same_origin(request):
            return refuse(event, 403, "origin")
        visitor = identity.visitor(
            request.cookies,
            request.client.host if request.client else None,
            request.headers.get("x-forwarded-for"),
        )
        if visitor is None:
            return refuse(event, 401, "no-visitor-cookie")
        if not attempts_limiter.allow(visitor.network_hash or "unknown"):
            return refuse(event, 429, "rate-limited")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return refuse(event, 413, "too-large")
        return visitor, raw

    @app.get("/healthz")
    @app.get("/health")
    async def healthz() -> dict[str, str]:
        """For the container health check and Cloud Run's startup probe: no cookie, no limit."""
        return {"status": "ok"}

    @app.get(messages.LEAVE_LINK_PATH)
    async def leave_link() -> Response:
        """Drop the recruiter link and use the public demo."""
        response = RedirectResponse("/", status_code=303)
        gone = CookieSpec(LINK_COOKIE, "", 0)
        response.headers.append("set-cookie", identity.cookie_header(gone))
        response.headers["cache-control"] = "no-store"
        return response

    @app.get("/ui/state")
    async def state(request: Request) -> JSONResponse:
        visitor = identity.visitor(request.cookies, None, None)
        now = identity.now()
        return reply(
            200,
            {
                "human": bool(visitor and visitor.passed_human_check(now)),
                "link": bool(visitor and visitor.link_id),
            },
        )

    @app.post("/ui/redeem")
    async def redeem(request: Request) -> JSONResponse:
        checked = await guarded(request, "link redeem refused")
        if isinstance(checked, JSONResponse):
            return checked
        visitor, raw = checked
        try:
            key = RedeemBody.model_validate_json(raw).key
        except ValidationError:
            return reply(404, {"ok": False})
        if not LINK_KEY.match(key):
            return reply(404, {"ok": False})
        try:
            link_id = await client.redeem_link(visitor, key)
        except ApiFailure:
            return reply(404, {"ok": False})
        return reply(
            200, {"ok": True}, identity.link_cookie(visitor.visitor_id, link_id)
        )

    @app.post("/ui/human")
    async def human(request: Request) -> JSONResponse:
        event = "human check refused"
        checked = await guarded(request, event)
        if isinstance(checked, JSONResponse):
            return checked
        visitor, raw = checked
        if settings.local_mode or verifier is None:
            return reply(404, {"ok": False})  # local mode has no Turnstile
        try:
            token = HumanBody.model_validate_json(raw).token
        except ValidationError:
            return refuse(event, 403, "bad-request")
        try:
            result = await verifier.verify(token)
        except Exception:  # noqa: BLE001  fail closed on anything at all
            return refuse(event, 403, "verifier-error")
        if not result.passed:
            return refuse(event, 403, result.reason)
        return reply(200, {"ok": True}, identity.human_cookie(visitor.visitor_id))

    demo = build_ui(client, identity).queue(default_concurrency_limit=40, max_size=200)
    app = gr.mount_gradio_app(
        app,
        demo,
        path="/",
        footer_links=[],
        css=CSS,
        js=NARROW_JS,
        head=head_html(settings),
    )
    # Locally every visitor shares one address, so the per-network cookie limit would only get in
    # the way; it is for the public deployment.
    app.add_middleware(StripQueryMiddleware)
    app.add_middleware(RelativeRootMiddleware)
    app.add_middleware(
        VisitorMiddleware,
        identity=identity,
        limiter=None if settings.local_mode else cookies_limiter,
    )
    return app


def main() -> None:
    settings = load_ui_settings()
    configure_logging("ui", cloud=not settings.local_mode)
    app = create_web_app(settings, ApiClient(settings))
    # access_log off: uvicorn's access line holds the client address and the URL. proxy_headers off:
    # X-Forwarded-For is read by our own code, with a hop count (identity.client_ip).
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        access_log=False,
        proxy_headers=False,
        log_config=None,  # our own logging setup stays in place
    )
