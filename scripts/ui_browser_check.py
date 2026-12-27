"""Open the UI in a real browser through a fake Cloud Run proxy, with a fake API. No cloud, no paid calls.

Reproduces the `gcloud run services proxy` failure: the proxy rewrites the Host header to a
run.app name the browser cannot reach, so Gradio put that name in the page's `root` and every
queue, stream and theme request went there. Checks that styling loads, the allowance shows a
number and a question streams to its final answer, and that no request left the proxy's address.

Run:  uv run --with playwright python scripts/ui_browser_check.py [--channel chrome|msedge]
Needs Chrome or Edge installed (no browser download). Exit code 0 means every check passed.
"""

import argparse
import asyncio
import json
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import uvicorn
from core.contracts import (
    Allowance,
    Citation,
    CreateSessionResponse,
    MessageAccepted,
    ResearchResult,
    RunEvent,
    RunStatus,
)
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from ui.client import ApiClient
from ui.settings import UiSettings
from ui.web import create_web_app

API_PORT, UI_PORT, PROXY_PORT = 18101, 18102, 18103
# What the real proxy sends as Host: a name the browser cannot resolve (it is not reachable).
UPSTREAM_HOST = "lifesci-ui-fake-uc.a.run.app.invalid"
RUN = uuid.uuid4()
ANSWER = "Semaglutide 2.4 mg lowered body weight by 14.9% over 68 weeks."


def fake_api() -> FastAPI:
    app = FastAPI()

    @app.get("/v1/allowance")
    async def allowance() -> Allowance:
        return Allowance(
            pool="public",
            limit=5,
            used=0,
            remaining=5,
            status="open",
            resets_at=datetime.now(UTC) + timedelta(hours=8),
        )

    @app.post("/v1/sessions", status_code=201)
    async def session() -> CreateSessionResponse:
        return CreateSessionResponse(
            session_id=uuid.uuid4(), created_at=datetime.now(UTC)
        )

    @app.post("/v1/sessions/{session_id}/messages", status_code=202)
    async def message(session_id: uuid.UUID) -> MessageAccepted:
        return MessageAccepted(run_id=RUN, status=RunStatus.QUEUED)

    @app.get("/v1/runs/{run_id}/events")
    async def events(run_id: uuid.UUID) -> StreamingResponse:
        citation = Citation.model_validate(
            {
                "document_id": "PMC123456",
                "passage_id": 1,
                "source_url": "https://europepmc.org/article/PMC/PMC123456",
                "section": "Results",
                "quote": "Mean weight change was -14.9%.",
            }
        )
        final = RunEvent(
            run_id=RUN,
            seq=2,
            type="final",
            result=ResearchResult(
                run_id=RUN,
                status=RunStatus.SUCCEEDED,
                answer=ANSWER,
                citations=[citation],
            ),
        )
        stage = RunEvent(run_id=RUN, seq=1, type="stage", stage="searching")

        async def stream():  # type: ignore[no-untyped-def]
            for event in (stage, final):
                yield f"data: {event.model_dump_json()}\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def fake_proxy() -> FastAPI:
    """Like `gcloud run services proxy` plus Cloud Run's front end: Host becomes a run.app name and
    X-Forwarded-Proto is https. Streams both ways, so event streams are not buffered."""
    app = FastAPI()
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{UI_PORT}", timeout=None)

    @app.api_route(
        "/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"]
    )
    async def forward(request: Request, path: str) -> Response:
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower()
            not in {"host", "content-length", "connection", "accept-encoding"}
        }
        headers["host"] = UPSTREAM_HOST
        headers["x-forwarded-proto"] = "https"
        upstream = await client.send(
            client.build_request(
                request.method,
                request.url.path,
                params=request.url.query.encode() and dict(request.query_params),
                headers=headers,
                content=await request.body(),
            ),
            stream=True,
        )
        skip = {"content-length", "transfer-encoding", "connection"}
        out = {k: v for k, v in upstream.headers.items() if k.lower() not in skip}

        async def body():  # type: ignore[no-untyped-def]
            async for chunk in upstream.aiter_raw():
                yield chunk
            await upstream.aclose()

        response = StreamingResponse(
            body(), status_code=upstream.status_code, headers=out
        )
        for cookie in upstream.headers.get_list("set-cookie"):
            response.headers.append("set-cookie", cookie)
        return response

    return app


def serve(app: FastAPI, port: int) -> uvicorn.Server:
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", access_log=False
        )
    )
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.1)
    if not server.started:
        raise SystemExit(f"server on {port} did not start")
    return server


def browse(channel: str, direct: bool) -> list[str]:
    """Drive the page; return the list of problems (empty means all good)."""
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    origin = f"http://127.0.0.1:{UI_PORT if direct else PROXY_PORT}"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=channel, headless=True)
        page = browser.new_page()
        seen: list[str] = []
        failed: list[str] = []
        page.on("request", lambda r: seen.append(r.url))
        # a stream the browser itself closes (ERR_ABORTED) is not a failure
        page.on(
            "requestfailed",
            lambda r: (
                failed.append(r.url) if "ERR_ABORTED" not in (r.failure or "") else None
            ),
        )
        page.goto(origin + "/", wait_until="domcontentloaded")
        try:
            page.wait_for_selector("#ls-composer textarea", timeout=15000)
        except Exception:  # noqa: BLE001
            hosts = sorted({u.split("/")[2] for u in seen if u.startswith("http")})
            print("hosts requested:", hosts, "| failed:", [u[:100] for u in failed][:5])
            browser.close()
            return ["the page never became usable (composer not found)"]
        # 1. the allowance shows a number, not "- of 5"
        try:
            page.wait_for_function(
                "document.querySelector('#ls-allow')?.innerText.includes('5 of 5')",
                timeout=20000,
            )
        except Exception:  # noqa: BLE001
            problems.append(
                "allowance line: "
                + (
                    page.inner_text("#ls-allow")
                    if page.query_selector("#ls-allow")
                    else "missing"
                )
            )
        # 2. styling: the page's own CSS applied, and the connection-lost banner is absent
        if page.evaluate("getComputedStyle(document.body).overflow") != "hidden":
            problems.append("page CSS not applied (body overflow is not hidden)")
        if (
            "Connection errored out" in page.content()
            or "Connection to the server was lost" in page.content()
        ):
            problems.append("connection-lost message is shown")
        # 3. a question streams to the end
        page.fill("#ls-composer textarea", "How much weight did STEP 5 patients lose?")
        page.keyboard.press("Enter")
        try:
            page.wait_for_function(
                f"document.querySelector('#ls-chat')?.innerText.includes({json.dumps(ANSWER[:30])})",
                timeout=30000,
            )
        except Exception:  # noqa: BLE001
            problems.append("the answer never appeared in the chat")
        # 4. nothing went to another host
        stray = sorted(
            {
                u.split("/")[2]
                for u in seen
                if u.startswith("http") and u.split("/")[2] != origin.split("/")[2]
            }
        )
        if stray or any(UPSTREAM_HOST in u for u in failed):
            problems.append(
                f"requests left the proxy address: {stray or 'failed requests to the upstream host'}"
            )
        if failed:
            problems.append(f"{len(failed)} request(s) failed, e.g. {failed[0][:90]}")
        # 5. a shared link with a query string (?utm_source=..., ?fbclid=...) must work: Gradio built
        #    "/?utm_source=x/gradio_api/queue/join" from the page address and every panel showed an error
        q = browser.new_page()
        bad: list[str] = []
        q.on("response", lambda r: bad.append(f"{r.status} {r.url[-60:]}") if r.status >= 400 else None)
        q.goto(origin + "/?utm_source=linkedin&fbclid=abc#keep-me", wait_until="domcontentloaded")
        try:
            q.wait_for_function(
                "/\\d of 5/.test(document.querySelector('#ls-allow')?.innerText || '')", timeout=20000
            )
        except Exception:  # noqa: BLE001
            problems.append("a query string on the address broke the page (allowance never loaded)")
        if "?" in q.url or not q.url.endswith("/#keep-me"):
            problems.append(f"the address should be the plain one with its fragment kept: {q.url}")
        if bad:
            problems.append(f"a query string caused failing requests: {bad[:2]}")
        q.close()
        browser.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="chrome")
    parser.add_argument(
        "--direct", action="store_true", help="skip the fake proxy (like Compose)"
    )
    args = parser.parse_args()
    serve(fake_api(), API_PORT)
    settings = UiSettings(api_url=f"http://127.0.0.1:{API_PORT}", port=UI_PORT)
    serve(create_web_app(settings, ApiClient(settings)), UI_PORT)
    serve(fake_proxy(), PROXY_PORT)
    problems = browse(args.channel, args.direct)
    for line in problems:
        print("FAIL:", line)
    print("browser check:", "FAILED" if problems else "passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
