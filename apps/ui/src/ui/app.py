"""The Gradio page: a thin client of the API (ADR 0017). It never touches the database or the model."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, cast

import gradio as gr
from core.contracts import ResearchResult, RunEvent, RunStatus
from core.logs import bind_run_id

from ui import messages, render
from ui.client import ApiClient, ApiFailure
from ui.identity import Visitor, VisitorIdentity
from ui.messages import Context

log = logging.getLogger("ui.app")
History = list[dict[str, str]]
Mode = Literal["baseline", "agentic"]
NO_CITATIONS = "_Citations appear here after an answer._"
# The longest the page waits for one answer once the API has accepted the question. The API's own
# run deadline is 120 s; this leaves room for a cold start of the agent. It is below the 300 s
# request limit of Cloud Run, so the page ends the wait with a message before Cloud Run cuts it.
RUN_DEADLINE = 200.0


@dataclass
class Update:
    """One yield of the question handler, in the order of the page's outputs."""

    history: History
    status: str
    citations: str
    limitations: str
    session_id: str
    textbox: str | None  # None leaves the box as it is
    allowance: str | None = None  # the always-visible line; None leaves it as it is
    busy: bool = False  # a question is running: the box is switched off


def allowance_html(ctx: Context, status: str) -> str:
    return f'<div class="ls-allow-line">{messages.allowance_line(ctx, status)}</div>'


def _tuple(u: Update) -> tuple[Any, ...]:
    if u.textbox is None:
        box = gr.update(interactive=not u.busy)
    else:
        box = gr.update(value=u.textbox, interactive=not u.busy)
    chips = gr.update(
        visible=not u.history
    )  # the example chips show only while the chat is empty
    line = gr.skip() if u.allowance is None else u.allowance
    return (
        u.history,
        u.status,
        u.citations,
        u.limitations,
        u.session_id,
        box,
        chips,
        line,
        gr.skip(),  # the notice under the box stays; only on_load writes it
    )


async def context_for(
    client: ApiClient, visitor: Visitor | None
) -> tuple[Context, str | None]:
    """The numbers and reset time for the wording, and the allowance line. Best effort: if the
    API cannot say, the ADR's defaults are used and the line is left alone."""
    is_link = bool(visitor and visitor.link_id)
    if visitor is None:
        return Context(is_link=is_link), None
    try:
        found = await client.allowance(visitor)
    except ApiFailure:
        return Context(is_link=is_link), None
    ctx = Context(
        limit=found.limit,
        left=found.remaining,
        reset=found.resets_at,
        is_link=found.pool == "links",
    )
    return ctx, allowance_html(ctx, found.status)


@dataclass
class Restored:
    """A conversation shown again after a reload, in the order of the page's outputs."""

    history: History
    session_id: str
    status: str
    citations: str
    limitations: str


RESTORED_STATUS = "_Showing your latest conversation._"


async def restore_conversation(
    client: ApiClient, visitor: Visitor | None, ctx: Context
) -> Restored | None:
    """The visitor's latest conversation, if the API has one, so a reload shows the answer to a
    question the page lost track of (a run that finished while the page was not listening). Best
    effort: any failure just means the page starts empty. Answers go through the same wording as
    live ones (model text is rendered inert)."""
    if visitor is None:
        return None
    try:
        found = await client.latest_session(visitor)
    except ApiFailure:
        return None
    if found is None or not found.messages:
        return None
    history: History = []
    last: ResearchResult | None = None
    for message in found.messages:
        if message.role == "user":
            history.append({"role": "user", "content": message.content})
        elif message.result is not None:
            last = message.result
            history.append(
                {"role": "assistant", "content": render.final_message(message.result, ctx)}
            )
    if found.messages[-1].role == "user":  # asked, and nothing was stored for it (yet)
        history.append({"role": "assistant", "content": messages.no_answer_yet(ctx)})
        last = None
    shown = last is not None and last.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED)
    return Restored(
        history,
        str(found.session_id),
        RESTORED_STATUS,
        render.citations_markdown(last) if shown and last and last.citations else NO_CITATIONS,
        render.limitations_markdown(last) if shown and last else "",
    )


async def run_question(
    client: ApiClient,
    question: str,
    mode: Mode,
    history: History,
    session_id: str,
    visitor: Visitor | None,
    require_human: bool = False,
    now: int | None = None,
    run_deadline: float = RUN_DEADLINE,
) -> AsyncIterator[Update]:
    """Ask one question and yield page updates as the run progresses.

    `visitor` comes from the signed cookies of this request (None: no valid cookie). With
    `require_human` a visitor without a recruiter link needs a passed Turnstile check; the API
    checks this again, so this is only for a clearer message. Earlier answers stay in `history`:
    every notice is added to it, never in place of it."""
    question = question.strip()
    if not question or len(question) > render.MAX_QUESTION:
        yield Update(history, "", NO_CITATIONS, "", session_id, None)
        return
    history = [*history, {"role": "user", "content": question}]
    events: list[RunEvent] = []
    result: ResearchResult | None = None
    accepted_run = False  # the API took the question: from here on it may be running
    yield Update(
        history,
        render.status_markdown(events),
        NO_CITATIONS,
        "",
        session_id,
        "",
        busy=True,
    )
    try:
        if visitor is None:
            raise ApiFailure("unauthenticated")
        if (
            require_human
            and visitor.link_id is None
            and not visitor.passed_human_check(int(time.time()) if now is None else now)
        ):
            raise ApiFailure("human_check")
        if not session_id:  # first question of this browser session
            session_id = str(await client.create_session(visitor))
        accepted = await client.post_message(
            visitor, uuid.UUID(session_id), question, mode
        )
        accepted_run = True
        if accepted.status is RunStatus.BLOCKED:  # G5: the question itself was flagged
            ctx, line = await context_for(client, visitor)
            history = [
                *history,
                {"role": "assistant", "content": messages.screened(ctx)},
            ]
            yield Update(
                history,
                render.stopped_status([], render.SCREENED_REASON),
                NO_CITATIONS,
                "",
                session_id,
                None,
                allowance=line,
            )
            return
        bind_run_id(
            accepted.run_id
        )  # logged here, and sent on by the API to the agent and MCP
        log.info("run started", extra={"mode": mode})
        stream = client.stream_events(visitor, accepted.run_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + run_deadline
        try:
            while True:
                try:
                    event = await asyncio.wait_for(
                        anext(stream), max(deadline - loop.time(), 0.001)
                    )
                except StopAsyncIteration:
                    break
                except TimeoutError:  # the wait is over: say so, never hang
                    raise ApiFailure("timeout") from None
                events.append(event)
                if event.type == "final":
                    result = event.result
                yield Update(
                    history,
                    render.status_markdown(events),
                    NO_CITATIONS,
                    "",
                    session_id,
                    None,
                    busy=True,
                )
        finally:
            await stream.aclose()
    except ApiFailure as failure:
        if failure.kind == "not_found":
            session_id = (
                ""  # the old session is gone or is not this visitor's: start a new one
            )
        if failure.kind in ("human_check", "unauthenticated"):
            ctx, line = Context(is_link=bool(visitor and visitor.link_id)), None
        else:  # the numbers and reset time for the wording
            ctx, line = await context_for(client, visitor)
        history = [
            *history,
            {"role": "assistant", "content": render.error_message(failure, ctx)},
        ]
        yield Update(
            history,
            render.stopped_status(
                events, render.failure_reason(failure), accepted=accepted_run
            ),
            NO_CITATIONS,
            "",
            session_id,
            None,
            allowance=line,
        )
        return
    log.info(
        "run finished", extra={"status": result.status.value if result else "none"}
    )
    ctx, line = await context_for(client, visitor)
    if result is None:
        history = [*history, {"role": "assistant", "content": render.NO_FINAL}]
        yield Update(
            history,
            render.status_markdown(events)
            if any(e.type == "error" for e in events)  # that line says it already
            else render.stopped_status(events, render.NO_FINAL_REASON, accepted=True),
            NO_CITATIONS,
            "",
            session_id,
            None,
            allowance=line,
        )
        return
    history = [
        *history,
        {"role": "assistant", "content": render.final_message(result, ctx)},
    ]
    shown = result.status in (RunStatus.SUCCEEDED, RunStatus.ABSTAINED)
    yield Update(
        history,
        render.status_markdown(events),
        render.citations_markdown(result)
        if shown and result.citations
        else NO_CITATIONS,
        render.limitations_markdown(result) if shown else "",
        session_id,
        None,
        allowance=line,
    )


SIDEBAR_WIDTH = 310  # was 480: about 35% narrower, the answer window gets the width
MAIN_GAP_PX = 16  # Gradio's gap between the header and the main column
HEADER_PX = 52  # the header bar height; the main column fills the rest
TOGGLE_PX = 44  # the side panel button: an easy tap target
PHONE_HEADER_PX = 66  # taller on a phone: title row and label row
TEAL = "#0F4C5C"  # header background, the same in the light and dark themes
BORDER_COLOR = "#93C5FD"  # the light blue border around the whole app
BORDER_PX = 1
NOTICE_ORANGE = "#BD5409"  # the notice line: 4.73:1 on white, 4.53:1 on the lightest gray
NOTICE_ORANGE_DARK = "#D2680F"  # 5.2:1 on the dark theme background
BORDER_MARGIN_PX = 6  # even space between the window edge and the border
# Height of the area inside the border. dvh follows a phone's moving address bar; vh is the fallback.
INNER_VH = f"calc(100vh - {2 * (BORDER_MARGIN_PX + BORDER_PX)}px)"
FOOTER_GAP_PX = 6  # the links sit about 4px above the border (the rest is the text box itself)
INNER_DVH = f"calc(100dvh - {2 * (BORDER_MARGIN_PX + BORDER_PX)}px)"

CSS = f"""
:root {{ --ls-inner: {INNER_VH}; --ls-side-pad: {SIDEBAR_WIDTH}px; --ls-header: {HEADER_PX}px; }}
/* (the 100dvh version of --ls-inner is set in web.py: Gradio drops an @supports block from here) */
html, body {{ overflow: hidden !important; height: 100%; margin: 0; font-size: 16px; }}
body {{ padding: {BORDER_MARGIN_PX}px !important; box-sizing: border-box; }}
/* The frame. The transform makes it the containing block of the fixed side panel, so the panel
   stays inside the border. overflow: hidden clips the rounded corners. */
gradio-app {{ display: block; box-sizing: border-box; height: 100%; position: relative;
  border: {BORDER_PX}px solid {BORDER_COLOR}; border-radius: 8px; overflow: hidden;
  transform: translateZ(0); }}
.gradio-container {{ max-width: none !important; padding: 0 !important; height: var(--ls-inner);
  overflow: hidden; font-size: 16px; }}
.gradio-container > .main, .gradio-container .wrap.sidebar-parent {{ height: var(--ls-inner); }}
.gradio-container .main, .gradio-container .wrap, .gradio-container .contain {{
  padding: 0 !important; gap: 0 !important; }}
/* Gradio keeps a 34px margin each side of the page while the panel is closed (room for its
   toggle). Use the full width instead, and leave room for the toggle inside the header. */
.gradio-container .main.app {{ margin-left: 0 !important; margin-right: 0 !important;
  width: 100% !important; max-width: none !important; }}
/* On a phone the open panel fits inside the frame, so its toggle arrow is not cut off. */
/* Up to tablet width the open panel starts below the header (and lies over the page), so the title
   and the research-use label are never covered. */
@media (max-width: 900px) {{
  .sidebar.open {{ top: var(--ls-header) !important; height: calc(100% - var(--ls-header)) !important; }}
}}
@media (max-width: 600px) {{
  .sidebar {{ width: calc(100vw - {2 * (BORDER_MARGIN_PX + BORDER_PX)}px) !important;
    max-width: calc(100vw - {2 * (BORDER_MARGIN_PX + BORDER_PX)}px) !important; }}
  /* The open panel covers the page on a phone instead of squeezing it to nothing. */
  .sidebar {{ right: calc({2 * (BORDER_MARGIN_PX + BORDER_PX)}px - 100vw) !important; }}
}}
body:has(.sidebar.open.right) .gradio-container {{
  padding-right: var(--ls-side-pad) !important; }}
/* The side panel and its toggle button stay above the header, so the button can always be pressed. */
.sidebar {{ z-index: 40 !important; }}
#ls-header {{ background: {TEAL}; color: #FFFFFF; height: var(--ls-header); flex: 0 0 auto;
  padding: 0 !important; border: 0; border-radius: 0; overflow: hidden; display: block; }}
#ls-header .html-container, #ls-header .prose {{ padding: 0 !important; margin: 0 !important;
  max-width: none !important; }}
#ls-header .ls-bar-inner {{ display: flex; align-items: center; gap: 10px; height: var(--ls-header);
  padding: 0 18px; width: 100%; min-width: 0; white-space: nowrap; box-sizing: border-box; }}
#ls-header .ls-name {{ font-size: 19px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.05em; color: #FFFFFF; flex: 0 0 auto; }}
#ls-header .ls-tagline {{ font-size: 14px; font-weight: 400; color: #D3E4E8;
  overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 1 1 auto; }}
#ls-header .ls-pill {{ margin-left: auto; font-size: 12px; font-weight: 400; color: #E3EEF1;
  background: rgba(255, 255, 255, 0.14); border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px; padding: 3px 10px; flex: 0 0 auto; }}
@media (max-width: 1200px) {{ #ls-header .ls-tagline {{ display: none; }} }}
/* The side panel button: a comfortable 44 px target, centred on the title row. (The phone header
   height, --ls-header, is set in web.py, where :root can be reached.) */
.sidebar .toggle-button {{ width: {TOGGLE_PX}px !important; height: {TOGGLE_PX}px !important;
  top: {(HEADER_PX - TOGGLE_PX) // 2}px !important; }}
@media (max-width: 600px) {{ .sidebar .toggle-button {{ top: 10px !important; }} }}
/* Phone: two rows. The title (smaller, never cut) on top with room on the right for the side panel
   button, the research-use label under it. The header grows; the page below follows its height. */
@media (max-width: 600px) {{
  #ls-header .ls-bar-inner {{ flex-wrap: wrap; align-content: center; gap: 4px 8px; padding: 0 60px 0 14px;
    white-space: normal; }}
  #ls-header .ls-name {{ font-size: 14px; letter-spacing: 0.02em; flex: 1 1 100%; min-width: 0;
    line-height: 1.2; white-space: nowrap; }}
  #ls-header .ls-pill {{ margin-left: 0; font-size: 12px; white-space: nowrap; }}
}}
#ls-main {{ width: 100%; margin: 0; padding: 8px 24px 0; min-height: 0;
  height: calc(var(--ls-inner) - var(--ls-header) - {MAIN_GAP_PX}px); display: flex; flex-direction: column; gap: 8px; }}
#ls-chat {{ flex: 1 1 0; min-height: 0; overflow: auto; }}
#ls-chat .message, #ls-chat .message * {{ font-size: 16px; }}
#ls-chat .message {{ padding: 8px 12px !important; }}
#ls-chips {{ flex: 0 0 auto; gap: 8px; flex-wrap: wrap; }}
#ls-chips button {{ font-size: 14px; padding: 4px 12px; min-width: 0; }}
#ls-composer {{ flex: 0 0 auto; }}
#ls-composer textarea {{ font-size: 16px; }}
/* The send button sits at the right end of the box, centred on its height whatever the number of
   lines. It is a flex sibling of the textarea (not laid over it), so text wraps before it and can
   never run under it; the textarea takes the remaining width and shrinks first. The selector
   `.submit-button` is also what the Enter key and the human-check hold use: keep it. */
#ls-composer .input-container {{ align-items: center !important; }}
#ls-composer .submit-button {{ align-self: center !important; flex: 0 0 auto; margin: 0 4px 0 0 !important; }}
#ls-composer textarea {{ min-width: 0; flex: 1 1 0; }}
/* One line under the question box: the notice at the left (it wraps on a narrow screen), the
   counter at the right end. */
#ls-bar {{ flex: 0 0 auto; display: grid !important; grid-template-columns: minmax(0, 1fr) auto;
  align-items: start; gap: 8px; margin: 0; }}
#ls-bar > * {{ min-width: 0 !important; width: auto !important; max-width: none !important; flex: none !important; }}
#ls-bar > #ls-count {{ white-space: nowrap; text-align: right; }}
#ls-count, #ls-count p, #ls-count .prose {{ font-size: 12px; line-height: 1.4; margin: 0; padding: 0;
  color: #595959; opacity: 1; }}
.dark #ls-count {{ color: #b8bec6; }}
.dark #ls-count p {{ color: #b8bec6; }}
.dark #ls-count .prose {{ color: #b8bec6; }}
#ls-mode label {{ font-size: 16px; padding: 2px 10px; }}
/* The side panel: 14px text. Long words (tool names such as mcp__kb__get_article_section) wrap and
   never make the panel scroll sideways. */
#ls-side, #ls-side * {{ font-size: 14px; overflow-wrap: anywhere; word-break: break-word; max-width: 100%; }}
#ls-side button[role="tab"] {{ font-size: 14px; }}
#ls-side pre, #ls-side code {{ white-space: pre-wrap !important; overflow-x: hidden !important; }}
#ls-side table {{ table-layout: fixed; width: 100%; }}
/* (not on .sidebar itself: its toggle button hangs outside its left edge) */
.sidebar .sidebar-content, #ls-side {{ overflow-x: hidden !important; }}
/* "Research use only..." in the panel: 12px and the same orange as the notice under the question
   box, light and dark, with no opacity (so the contrast stays at or above 4.5:1). */
#ls-about, #ls-about p, #ls-about .prose, #ls-about .md {{ font-size: 12px !important; line-height: 1.4;
  color: {NOTICE_ORANGE} !important; opacity: 1 !important; }}
/* One rule per selector: Gradio's scoping mangles a comma list that starts with .dark. */
.dark #ls-about {{ color: {NOTICE_ORANGE_DARK} !important; }}
.dark #ls-about p {{ color: {NOTICE_ORANGE_DARK} !important; }}
.dark #ls-about .prose {{ color: {NOTICE_ORANGE_DARK} !important; }}
.dark #ls-about .md {{ color: {NOTICE_ORANGE_DARK} !important; }}
#ls-about {{ margin-top: 8px; }}
#ls-allow, #ls-notice, #ls-footer {{ flex: 0 0 auto; min-height: 0 !important; }}
#ls-notice {{ position: relative; overflow: visible; }}
#ls-allow .html-container, #ls-notice .html-container, #ls-footer .html-container {{
  padding: 0 !important; min-height: 0 !important; }}
.ls-allow-line {{ font-size: 14px; opacity: 0.85; padding: 0 2px; }}
/* The line under the question box: small, soft orange so it does not blend in with the gray text
   around it. The lightest orange that still reaches 4.5:1 (the accessibility minimum for small
   text) against the page background: #BD5409 is 4.73:1 on white (4.53:1 on the lightest gray, #f9fafb); #D2680F is 5.2:1 on the dark
   theme's background (#0b0f19). "About this demo" is the same orange and underlined, so it reads
   as a link. No box, icon or bold. The open text floats over the chat, just above the question box
   (fixed, placed by the page script from the box's top edge), so the box and the send button
   neither move nor are covered. */
.ls-about-line {{ font-size: 12px; line-height: 1.4; color: {NOTICE_ORANGE}; padding: 0 2px; }}
.dark .ls-about-line {{ color: {NOTICE_ORANGE_DARK}; }}
.ls-about-btn {{ display: inline; margin: 0; padding: 0; border: 0; background: none; font: inherit;
  color: inherit; text-decoration: underline; text-underline-offset: 2px; cursor: pointer; border-radius: 3px; }}
.ls-about-btn:focus-visible {{ outline: 2px solid #2563EB; outline-offset: 2px; }}
/* No loading bar, border pulse or timer anywhere: progress is told in words in Status. The events
   already ask Gradio for no progress display (show_progress="hidden"); these rules are the second
   line, in case a Gradio update or a new event brings one back. */
.progress-text, .progress-level, .progress-level-inner, .eta-bar, .meta-text, .meta-text-center,
.loader, .timer, .translucent {{ display: none !important; }}
.generating, .pending, .wrap.center.full, .wrap.default.full, .wrap.default.minimal {{
  animation: none !important; border-color: transparent !important; }}
.wrap.center.full, .wrap.default.full, .wrap.default.minimal {{ display: none !important; }}
.ls-about-body[hidden] {{ display: none; }}
.ls-about-body {{ position: fixed; left: 0; width: 0; bottom: 0;
  max-height: 40vh; max-height: 40dvh; overflow: auto; box-sizing: border-box; padding: 10px 12px; z-index: 20;
  font-size: 14px; line-height: 1.45; color: var(--body-text-color, #1f2937);
  background: var(--background-fill-primary, #ffffff); border: 1px solid var(--border-color-primary, #d1d5db);
  border-radius: 8px; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.15); }}
.ls-footer-links {{ font-size: 13px; line-height: 1.2; text-align: center; opacity: 0.85;
  padding: 0 0 {FOOTER_GAP_PX}px; }}
.ls-footer-links a, #ls-chat .message a {{ color: #2563EB; }}
"""

# Close the side panel on narrow screens (Gradio opens it by default).
NARROW_JS = """
() => {
  if (window.innerWidth < 900) {
    const t = document.querySelector('.sidebar .toggle-button');
    if (t) t.click();
  }
}
"""

GITHUB_URL = messages.GITHUB_URL
LINKEDIN_URL = messages.LINKEDIN_URL
FOOTER_HTML = (
    f'<div class="ls-footer-links">{messages.GITHUB} &middot; {messages.LINKEDIN}</div>'
)

ABOUT = "Research use only. Answers cite indexed open-access articles only."


def build_ui(client: ApiClient, identity: VisitorIdentity) -> gr.Blocks:
    with gr.Blocks(title=render.APP_NAME, fill_height=True) as demo:
        session = gr.State("")
        local = identity.settings.local_mode
        with (
            gr.Sidebar(
                label="Details", position="right", width=SIDEBAR_WIDTH, open=True
            ),
            gr.Column(elem_id="ls-side"),
        ):
            with gr.Tabs():
                with gr.Tab("Status"):
                    status = gr.Markdown("_Nothing running._", elem_id="ls-status")
                with gr.Tab("Citations"):
                    citations = gr.Markdown(NO_CITATIONS)
                with gr.Tab("Limitations"):
                    limitations = gr.Markdown(render.LIMITATIONS_PANEL)
            gr.Markdown(ABOUT, elem_id="ls-about")
            # Local trials only (public visitors and links use agentic mode): the mode switch lives in the
            # side panel, so it takes no room from the line under the question box.
            mode = gr.Radio(
                ["agentic", "baseline"],
                value="agentic",
                show_label=False,
                container=False,
                elem_id="ls-mode",
                visible=local,
            )
        gr.HTML(render.header_html(), elem_id="ls-header", padding=False)
        with gr.Column(elem_id="ls-main"):
            allow_line = gr.HTML(
                allowance_html(Context(), "open"), elem_id="ls-allow", padding=False
            )
            chat = gr.Chatbot(
                show_label=False,
                container=False,
                elem_id="ls-chat",
                height="100%",
                buttons=[],
                layout="bubble",
            )
            with gr.Row(elem_id="ls-chips") as chips:
                example_buttons = [
                    gr.Button(label, size="sm", elem_classes="ls-chip")
                    for label in (
                        "STEP 5 weight loss",
                        "SUSTAIN 6 cardiovascular",
                        "Unanswerable (ibuprofen dose)",
                    )
                ]
            box = gr.Textbox(
                show_label=False,
                container=False,
                elem_id="ls-composer",
                placeholder="Ask a research question about the indexed literature",
                max_length=render.MAX_QUESTION,
                lines=1,  # starts one line high and grows as the visitor types
                max_lines=8,
                submit_btn=True,
            )
            with gr.Row(elem_id="ls-bar"):
                notice = gr.HTML(
                    messages.notice(Context(), cloudflare=not local),
                    elem_id="ls-notice",
                    padding=False,
                )
                counter = gr.Markdown(render.counter_label(""), elem_id="ls-count")
            gr.HTML(FOOTER_HTML, elem_id="ls-footer", padding=False)

        async def ask(
            q: str, m: str, h: History, s: str, request: gr.Request
        ) -> AsyncIterator[tuple[Any, ...]]:
            visitor = visitor_of(identity, request)
            key = (request.session_hash if request else None) or ""
            if key in running:  # a second submit while a question runs is ignored
                yield tuple(gr.skip() for _ in range(9))
                return
            running.add(key)
            try:
                async for update in run_question(
                    client,
                    q,
                    cast(Mode, m) if local else "agentic",
                    h,
                    s,
                    visitor,
                    identity.settings.require_human,
                ):
                    yield _tuple(update)
            finally:
                running.discard(key)

        async def on_load(request: gr.Request) -> tuple[Any, ...]:
            """The allowance line and the notice with this visitor's own numbers, and the visitor's
            latest conversation if there is one (a reload shows an answer the page lost)."""
            visitor = visitor_of(identity, request)
            ctx, line = await context_for(client, visitor)
            text = messages.notice(ctx, cloudflare=not local and not ctx.is_link)
            kept = await restore_conversation(client, visitor, ctx)
            if kept is None:
                return (line or gr.skip(), text) + tuple(gr.skip() for _ in range(6))
            return (
                line or gr.skip(),
                text,
                kept.history,
                kept.session_id,
                kept.status,
                kept.citations,
                kept.limitations,
                gr.update(visible=not kept.history),
            )

        running: set[str] = set()
        outputs = [
            chat,
            status,
            citations,
            limitations,
            session,
            box,
            chips,
            allow_line,
            notice,
        ]
        demo.load(
            on_load,
            None,
            [allow_line, notice, chat, session, status, citations, limitations, chips],
            api_visibility="private",
            show_progress="hidden",
        )
        # api_visibility="private": no public API endpoints for the handlers (ADR 0019: show_api off).
        box.submit(
            ask,
            [box, mode, chat, session],
            outputs,
            api_visibility="private",
            show_progress="hidden",
            concurrency_limit=CONCURRENCY,
        )
        box.change(
            render.counter_label, box, counter, api_visibility="private", show_progress="hidden"
        )
        for button, text in zip(example_buttons, render.EXAMPLES, strict=True):
            button.click(
                lambda t=text: t, None, box, api_visibility="private", show_progress="hidden"
            )
    return demo


# Questions in flight at once in one UI instance. Gradio's default of 1 would make every visitor
# wait for the one before. The API's own admission control bounds the real work (ADR 0019).
CONCURRENCY = 40


def visitor_of(identity: VisitorIdentity, request: gr.Request | None) -> Visitor | None:
    """The verified visitor behind a Gradio event: signed cookies, network from the connection."""
    inner = None if request is None else request.request
    if inner is None:
        return None
    peer = inner.client.host if inner.client else None
    return identity.visitor(inner.cookies, peer, inner.headers.get("x-forwarded-for"))
