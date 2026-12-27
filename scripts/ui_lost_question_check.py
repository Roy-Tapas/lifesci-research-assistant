"""Reproduce the lost question of 26 December 2026 in a real browser, with fake servers. No cloud.

What happened: Cloud Run ran two UI instances at once and session affinity was off, so the join of
a question (POST /gradio_api/queue/join) and its event stream (GET /gradio_api/queue/data) reached
different instances. The run was done and counted on one instance; the page waited on the other,
with every panel loading, the question not in the chat and Status on "Nothing running".

Here two real UI servers stand behind a proxy that sends the join to instance B and everything else
to instance A (the incident's split). A fake API keeps the run's result. Each scenario is run with
Enter and with the send button, and with the page's pending script off ("old") and on ("new"):

  fresh        right after the page loaded
  held         during the Turnstile hold (fake widget; the check passes a moment later)
  slow-api     the API takes 6 s to accept the question
  dropped      the UI server is killed while the question runs
  split        the incident: join and stream on different instances
  split+reload as split, then the page is reloaded: the answer must be shown
  sticky       the same split, but the proxy keeps each browser on one instance (session affinity)

Checks: the question is in the page within 1 s of sending; Status shows progress, not "Nothing
running"; a wait that cannot finish ends with a clear message; a reload shows the finished answer.

Run:  uv run --with playwright python scripts/ui_lost_question_check.py [--channel chrome|msedge]
Exit code 0 means every "new" check passed. Saves screenshots to --out.
"""

import argparse
import asyncio
import random
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

sys.path.insert(0, str(Path(__file__).parent))
import ui_browser_check as b
from core.contracts import (
    Allowance,
    CreateSessionResponse,
    MessageAccepted,
    RunStatus,
)
from ui import web
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.turnstile import VerifyResult
from ui.web import create_web_app

API_PORT = 18141
A_PORT, B_PORT, PROXY_PORT = 18142, 18143, 18144
ANSWER = b.ANSWER
QUESTION = "How much weight did STEP 5 patients lose?"
SESSION = uuid.uuid4()
RUN = uuid.uuid4()
STATE = {"post_delay": 0.0, "finished": False, "asked": False, "stream_runs": 0}


def fake_api() -> FastAPI:
    app = FastAPI()
    base = b.fake_api()

    @app.get("/v1/allowance")
    async def allowance() -> Allowance:
        return Allowance(pool="public", limit=5, used=1 if STATE["asked"] else 0,
                         remaining=4 if STATE["asked"] else 5, status="open",
                         resets_at=datetime.now(UTC) + timedelta(hours=8))

    @app.post("/v1/sessions", status_code=201)
    async def session() -> CreateSessionResponse:
        return CreateSessionResponse(session_id=SESSION, created_at=datetime.now(UTC))

    @app.get("/v1/sessions/latest")
    async def latest() -> Response:
        if not STATE["asked"]:
            return Response('{"detail":{"code":"not_found"}}', 404, media_type="application/json")
        now = datetime.now(UTC).isoformat()
        messages = [{"role": "user", "content": QUESTION, "created_at": now, "result": None}]
        if STATE["finished"]:
            messages.append({"role": "assistant", "content": ANSWER, "created_at": now, "result": {
                "run_id": str(RUN), "status": "succeeded", "answer": ANSWER, "citations": [{
                    "document_id": "PMC123456", "passage_id": 1, "section": "Results",
                    "source_url": "https://europepmc.org/article/PMC/PMC123456",
                    "quote": "Mean weight change was -14.9%."}]}})
        import json
        return Response(json.dumps({"session_id": str(SESSION), "created_at": now,
                                    "messages": messages}), 200, media_type="application/json")

    @app.post("/v1/sessions/{session_id}/messages", status_code=202)
    async def message(session_id: uuid.UUID) -> MessageAccepted:
        await asyncio.sleep(STATE["post_delay"])
        STATE["asked"] = True
        return MessageAccepted(run_id=RUN, status=RunStatus.QUEUED)

    @app.get("/v1/runs/{run_id}/events")
    async def events(run_id: uuid.UUID) -> StreamingResponse:
        response = await base.router.routes[-1].endpoint(run_id)  # the browser check's stream
        STATE["stream_runs"] += 1

        async def body():  # type: ignore[no-untyped-def]
            async for chunk in response.body_iterator:
                yield chunk
            STATE["finished"] = True

        return StreamingResponse(body(), media_type="text/event-stream")

    return app


class AlwaysHuman:
    async def verify(self, token: str) -> VerifyResult:
        return VerifyResult(passed=True, reason="ok")


FAKE_TURNSTILE = (
    "window.turnstile = {render: function (el, o) { window.__lsPass = function () { o.callback('t'); }; }};"
)


SILENT = -1


async def silent():  # type: ignore[no-untyped-def]
    """What the logs show for the instance that held the page's stream: open for the full 300 s
    (Cloud Run cut it, "Truncated response body"), with nothing ever sent."""
    yield b": open\n\n"
    await asyncio.sleep(3600)


def proxy(route) -> FastAPI:  # type: ignore[no-untyped-def]
    """Forwards to the instance route(request) picks. Streams both ways."""
    app = FastAPI()
    client = httpx.AsyncClient(timeout=None)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"])
    async def forward(request: Request, path: str) -> Response:
        if CUT["on"]:
            return Response(status_code=503)
        port = route(request)
        if port == SILENT:  # the stream reached an instance that knows nothing of the question
            return StreamingResponse(silent(), media_type="text/event-stream")
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in {"content-length", "connection", "accept-encoding"}}
        upstream = await client.send(client.build_request(
            request.method, f"http://127.0.0.1:{port}{request.url.path}",
            params=dict(request.query_params), headers=headers, content=await request.body()),
            stream=True)
        skip = {"content-length", "transfer-encoding", "connection"}
        out = {k: v for k, v in upstream.headers.items() if k.lower() not in skip}

        async def body():  # type: ignore[no-untyped-def]
            try:
                async for chunk in upstream.aiter_raw():
                    if CUT["on"]:
                        raise ConnectionResetError("the connection was cut")
                    yield chunk
            finally:
                await upstream.aclose()

        response = StreamingResponse(body(), status_code=upstream.status_code, headers=out)
        for cookie in upstream.headers.get_list("set-cookie"):
            response.headers.append("set-cookie", cookie)
        return response

    return app


def settings(port: int, production: bool) -> UiSettings:
    if not production:
        return UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=port)
    key = "k" * 40
    return UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=port, local_mode=False,
                      assertion_key=key, cookie_secret=key, turnstile_site_key="fake-site-key",
                      turnstile_secret="fake-secret")


def start_ui(port: int, production: bool = False):  # type: ignore[no-untyped-def]
    s = settings(port, production)
    return b.serve(create_web_app(s, ApiClient(s), verifier=AlwaysHuman() if production else None), port)


def stop(server) -> None:  # type: ignore[no-untyped-def]
    server.force_exit = True
    server.should_exit = True
    t0 = time.time()
    while server.started and time.time() - t0 < 10:
        time.sleep(0.1)


HEALED = {"on": False}
CUT = {"on": False}  # the proxy drops every open stream and refuses new requests


def safe_state(page) -> dict:  # type: ignore[no-untyped-def]
    try:
        return page.evaluate(STATE_JS)  # type: ignore[no-any-return]
    except Exception:  # noqa: BLE001  the page navigated: report what is known
        return {"chat": "", "status": "", "disabled": None}


STATE_JS = """() => ({
  chat: (document.querySelector('#ls-chat') || {}).innerText || '',
  status: (document.querySelector('#ls-status') || {}).innerText || '',
  disabled: document.querySelector('#ls-composer textarea')?.disabled})"""


def watch(page, how: str, wait_s: float, kill=None) -> dict:  # type: ignore[no-untyped-def]
    """Send, then watch for wait_s seconds. Returns what the visitor could see, and when."""
    page.fill("#ls-composer textarea", QUESTION)
    t0 = time.time()
    if how == "enter":
        page.keyboard.press("Enter")
    else:
        page.click("#ls-composer .submit-button")
    out: dict = {"question_s": None, "progress_s": None, "answer_s": None, "lost_s": None,
                 "nothing_running_at_1s": None}
    while time.time() - t0 < wait_s:
        page.wait_for_timeout(100)
        if kill is not None and time.time() - t0 > 0.7:
            kill()  # the connection drops while the question runs
            kill = None
        s = safe_state(page)
        t = time.time() - t0
        if out["question_s"] is None and QUESTION in s["chat"]:
            out["question_s"] = round(t, 2)
        if out["progress_s"] is None and any(w in s["status"] for w in ("Sending", "Waiting", "Stage", "Stopped")):
            out["progress_s"] = round(t, 2)
        if out["nothing_running_at_1s"] is None and t >= 1.0:
            out["nothing_running_at_1s"] = "Nothing running" in s["status"]
        if out["answer_s"] is None and "Semaglutide" in s["chat"]:
            out["answer_s"] = round(t, 2)
        if out["lost_s"] is None and any(w in s["chat"] for w in ("lost the connection", "taking longer", "went wrong")):
            out["lost_s"] = round(t, 2)
    out["final"] = safe_state(page)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--out", default=r"C:\AI\LifeSci_screens")
    parser.add_argument("--scenarios", default="", help="comma list; default all")
    parser.add_argument("--versions", default="old,new", help='"new" skips the old-page comparison')
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    b.serve(fake_api(), API_PORT)
    from playwright.sync_api import sync_playwright

    # shorter limits so a lost wait ends within the check (the real ones are in ui.web)
    web.PENDING_FIRST_MS, web.PENDING_TOTAL_MS = 4000, 14000
    problems: list[str] = []
    rows: list[str] = []
    real_pending = web._pending_js
    sticky: dict[str, int] = {}

    def split_route(request: Request) -> int:
        """The incident: the join runs on B (where the handler ran), the page's event stream is held
        open by another instance that never gets the event, everything else is served by A."""
        if HEALED["on"]:  # the extra instance is gone: a reload reaches one healthy instance
            return A_PORT
        if request.url.path.endswith("/queue/join"):
            return B_PORT
        return SILENT if request.url.path.endswith("/queue/data") else A_PORT

    def sticky_route(request: Request) -> int:  # session affinity: a browser stays on one instance
        key = request.cookies.get("aff") or request.client.host if request.client else "x"
        return sticky.setdefault(key, random.choice([A_PORT, B_PORT]))

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        for version in args.versions.split(","):
            web._pending_js = (lambda: "") if version == "old" else real_pending
            for how in ("enter", "button"):
                for scenario in ("fresh", "held", "slow-api", "dropped", "split", "split+reload", "sticky"):
                    if args.scenarios and scenario not in args.scenarios.split(","):
                        continue
                    STATE.update(post_delay=6.0 if scenario == "slow-api" else 0.0,
                                 finished=False, asked=False, stream_runs=0)
                    production = scenario == "held"
                    a = start_ui(A_PORT, production)
                    bsrv = start_ui(B_PORT, production) if scenario.startswith(("split", "sticky")) else None
                    prox = None
                    CUT["on"] = False
                    HEALED["on"] = False
                    if scenario.startswith("split") or scenario == "dropped":
                        prox = b.serve(proxy(split_route if scenario != "dropped" else (lambda r: A_PORT)), PROXY_PORT)
                    elif scenario == "sticky":
                        prox = b.serve(proxy(sticky_route), PROXY_PORT)
                    origin = f"http://127.0.0.1:{PROXY_PORT if prox else A_PORT}"
                    page = browser.new_page(viewport={"width": 1366, "height": 768})
                    if production:
                        page.route("https://challenges.cloudflare.com/**", lambda r: r.fulfill(
                            body=FAKE_TURNSTILE, content_type="application/javascript"))
                    page.goto(origin + "/", wait_until="domcontentloaded")
                    page.wait_for_selector("#ls-composer textarea", timeout=20000)
                    page.wait_for_timeout(1500)
                    if production:
                        page.wait_for_function("typeof window.__lsPass === 'function'", timeout=15000)
                    if production:  # held: send, then the check passes a moment later
                        page.fill("#ls-composer textarea", QUESTION)
                        if how == "enter":
                            page.keyboard.press("Enter")
                        else:
                            page.click("#ls-composer .submit-button")
                        page.wait_for_selector("#ls-human-wait", timeout=5000)
                        page.wait_for_timeout(1000)
                        t0 = time.time()
                        page.evaluate("window.__lsPass()")
                        res: dict = {"question_s": None, "progress_s": None, "answer_s": None,
                                     "lost_s": None, "nothing_running_at_1s": None}
                        while time.time() - t0 < 8:
                            page.wait_for_timeout(100)
                            st = safe_state(page)
                            t = time.time() - t0
                            if res["question_s"] is None and QUESTION in st["chat"]:
                                res["question_s"] = round(t, 2)
                            if res["progress_s"] is None and any(
                                w in st["status"] for w in ("Sending", "Waiting", "Stage")):
                                res["progress_s"] = round(t, 2)
                            if res["answer_s"] is None and "Semaglutide" in st["chat"]:
                                res["answer_s"] = round(t, 2)
                        res["final"] = safe_state(page)
                    else:
                        res = watch(page, how, 8 if scenario in ("fresh", "slow-api") else 17,
                                    kill=(lambda: CUT.update(on=True)) if scenario == "dropped" else None)
                    if scenario == "split" and version == "new" and how == "enter":
                        page.screenshot(path=str(out / "lost-question-split-message.png"))
                    reload_answer = None
                    if scenario == "split+reload":
                        page.wait_for_timeout(2000)  # the run finishes on the fake API
                        HEALED["on"] = True
                        page.reload(wait_until="domcontentloaded")
                        page.wait_for_selector("#ls-composer textarea", timeout=20000)
                        try:
                            page.wait_for_function(
                                "document.querySelector('#ls-chat')?.innerText.includes('Semaglutide')",
                                timeout=8000)
                            reload_answer = True
                        except Exception:  # noqa: BLE001
                            reload_answer = False
                        if version == "new" and how == "enter":
                            page.screenshot(path=str(out / "lost-question-after-reload.png"))
                    page.close()
                    for srv in (a, bsrv, prox):
                        if srv is not None:
                            stop(srv)
                    row = (f"{version:3} {how:6} {scenario:13} question_in={res['question_s']}s "
                           f"progress={res['progress_s']}s answer={res['answer_s']}s "
                           f"ended_with_message={res['lost_s']}s "
                           f"reload_shows_answer={reload_answer}")
                    rows.append(row)
                    print(row)
                    if version == "new":
                        tag = f"{how}/{scenario}"
                        if res["question_s"] is None or res["question_s"] > 1.0:
                            problems.append(f"{tag}: the question was not in the page within 1 s")
                        if res["progress_s"] is None:
                            problems.append(f"{tag}: Status showed no progress")
                        if res["nothing_running_at_1s"]:
                            problems.append(f"{tag}: Status still said 'Nothing running' after 1 s")
                        cannot_finish = scenario in ("split", "split+reload", "dropped")
                        if cannot_finish and res["lost_s"] is None and res["answer_s"] is None:
                            problems.append(f"{tag}: a wait that cannot finish never ended with a message")
                        if not cannot_finish and res["answer_s"] is None:
                            problems.append(f"{tag}: the answer never appeared")
                        if scenario == "split+reload" and not reload_answer:
                            problems.append(f"{tag}: a reload did not show the finished answer")
        browser.close()
    for line in problems:
        print("FAIL:", line)
    print("lost-question check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
