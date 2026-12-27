"""Pure functions turning API results into text for the page. Retrieved text is data, never instructions."""

import re
from html import escape
from urllib.parse import quote as url_quote
from urllib.parse import urlsplit

from core.contracts import ResearchResult, RunEvent, RunStatus

from ui import messages
from ui.client import ApiFailure, FailureKind
from ui.messages import Context

APP_NAME = "LifeSci Research Intelligence"
TAGLINE = "Grounded GLP-1 trial answers"
DISCLAIMER = "Research use only \u00b7 Not medical advice"


def header_html() -> str:
    """The header bar: app name, tagline and the research-use pill. Fixed text, no user input."""
    return (
        '<div class="ls-bar-inner">'
        f'<span class="ls-name">{escape(APP_NAME)}</span>'
        f'<span class="ls-tagline">{escape(TAGLINE)}</span>'
        f'<span class="ls-pill">{escape(DISCLAIMER)}</span>'
        "</div>"
    )


MAX_QUESTION = 2000

# --- model and passage text is data: shown, never acted on --------------------------------------
# The answer, the limitations and the quotes come from a model or from papers, so they can hold
# markdown links, images and tags that someone planted. The threat model says the page must not
# render links or images from answer text: `inert` turns them into plain text first.
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_REF_DEFINITION = re.compile(r"^[ \t]*\[[^\]]+\]:[ \t]*\S.*$", re.MULTILINE)
_CITE_TAG = re.compile(r"^P\d+$")
_BARE_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>`]+")


def _keep_tag(match: re.Match[str]) -> str:
    text = match.group(1)
    return f"[{text}]" if _CITE_TAG.match(text) else text  # [P3] stays a citation tag


def inert(text: str) -> str:
    """Text that renders as itself: no link, no image, no tag, no clickable address.

    Images become their alt text and links their label (a `[P3]` tag is kept). Reference-style
    links lose their definitions. `<` and `>` become entities, so no raw tag survives (the chat
    component sanitises HTML as well; this does not rely on it). A bare address is put in a code
    span so the page does not turn it into a link."""
    text = _IMAGE.sub(lambda m: m.group(1), text)
    text = _LINK.sub(_keep_tag, text)
    text = _REF_DEFINITION.sub("", text)
    text = _REF_LINK.sub(lambda m: m.group(1), text)
    text = _BARE_URL.sub(lambda m: f"`{m.group(0)}`", text)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def safe_url(url: str) -> str | None:
    """An http(s) address that is safe inside a markdown link, or None."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return url_quote(url, safe=":/?#[]@!$&'*+,;=%-._~")

LIMITATIONS_PANEL = """\
- For research use only. This is not medical advice and not a substitute for a clinician.
- Answers use only the indexed open-access PubMed Central articles, so relevant evidence may be missing.
- The AI can be wrong. Every claim should be checked against the cited passages.
- If the evidence is insufficient, the system says so instead of guessing."""

EXAMPLES: tuple[str, str, str] = (
    "What weight loss did the STEP 5 trial report for semaglutide 2.4 mg versus placebo at 104 weeks?",
    "What did the SUSTAIN 6 trial find about cardiovascular outcomes with semaglutide?",
    "What is the recommended dose of ibuprofen for a child with a fever?",
)

_PLAIN: dict[FailureKind, str] = {
    "screening_unavailable": "The safety check is not available right now, so your question was not processed. Please try again shortly.",
    "validation": f"Please enter a question of 1 to {MAX_QUESTION} characters.",
    "conflict": "That request clashes with an earlier one. Please ask again.",
    "unauthenticated": "We couldn't identify this browser. Please reload the page and try again.",
    "not_found": "That conversation is no longer available. Ask again to start a new one.",
}

NO_FINAL = "The run ended without an outcome. Please ask again."


def error_message(failure: ApiFailure, ctx: Context | None = None) -> str:
    """The polite message for a failure. The API's code picks the wording; it is never shown."""
    ctx = ctx or Context()
    shared = messages.links_shared if ctx.is_link else messages.public_shared
    by_code = {
        "visitor_limit": messages.visitor_limit,
        "network_limit": messages.network_limit,
        "pool_limit": shared,
        "spend_cap": shared,
        "link_limit": messages.link_used_up,
        "link_expired": messages.link_expired,
        "link_revoked": messages.link_unusable,
        "link_unavailable": messages.link_unusable,
        "kill_switch": messages.paused,
        "busy": messages.busy,
        "human_check_required": messages.turnstile_failed,
    }
    if failure.code in by_code:
        return by_code[failure.code](ctx)
    match failure.kind:
        case "timeout":
            return messages.timed_out(ctx)
        case "quota":
            return messages.visitor_limit(ctx)
        case "kill_switch":
            return messages.paused(ctx)
        case "human_check":
            return messages.turnstile_failed(ctx)
        case "link_unavailable":
            return messages.link_unusable(ctx)
        case "network" | "other":
            return messages.system_error(ctx)
        case kind:
            return _PLAIN[kind]


def counter_label(text: str) -> str:
    return f"{len(text)}/{MAX_QUESTION}"


# What a visitor reads for a finished run. Only the words change; the stored status and the API keep
# their values.
FINISHED_WORDS: dict[RunStatus, str] = {
    RunStatus.SUCCEEDED: "answered",
    RunStatus.ABSTAINED: "not answered",
}


def status_line(event: RunEvent) -> str | None:
    if event.type == "stage" and event.stage:
        return f"- Stage: **{event.stage.value}**"
    if event.type == "tool" and event.tool:
        ms = f" ({event.latency_ms} ms)" if event.latency_ms is not None else ""
        return f"- Tool: `{event.tool.value}`{ms}"
    if event.type == "warning":
        return "- Warning from the run"
    if event.type == "error":
        return "- The stream ended without an outcome"
    if event.type == "final" and event.result:
        return f"- Finished: **{FINISHED_WORDS.get(event.result.status, event.result.status.value)}**"
    return None


WAITING = "_Waiting for the run to start..._"

# The Status panel's reason when a question did not run, or stopped. One short phrase for every
# reason code the API can give and every failure the page itself can raise. Fixed text only.
_CODE_REASON: dict[str, str] = {
    "visitor_limit": "your daily limit is used up",
    "quota_exceeded": "your daily limit is used up",
    "network_limit": "the limit for your network is used up",
    "pool_limit": "the shared daily limit is used up",
    "spend_cap": "the shared daily limit is used up",
    "link_limit": "this link's daily limit is used up",
    "link_expired": "this link has expired",
    "link_revoked": "this link can't be used",
    "link_unavailable": "this link can't be used",
    "kill_switch": "the demo is paused",
    "busy": "the demo is busy",
    "human_check_required": "the person check did not pass",
}
_KIND_REASON: dict[FailureKind, str] = {
    "quota": "a daily limit is used up",
    "kill_switch": "the demo is paused",
    "screening_unavailable": "the safety check is not available",
    "validation": "the question was not accepted",
    "conflict": "the question clashed with an earlier one",
    "unauthenticated": "this browser could not be identified",
    "human_check": "the person check did not pass",
    "link_unavailable": "this link can't be used",
    "not_found": "the conversation is no longer available",
    "network": "the server could not be reached",
    "timeout": "no answer arrived in time",
    "other": "something went wrong on our side",
}
SCREENED_REASON = "the safety check stopped the question"
NO_FINAL_REASON = "the run ended without an outcome"


def failure_reason(failure: ApiFailure) -> str:
    """Why the question did not run (or stopped), in a few plain words for the Status panel."""
    return _CODE_REASON.get(failure.code or "") or _KIND_REASON[failure.kind]


def stopped_status(
    events: list[RunEvent], reason: str, *, accepted: bool = False
) -> str:
    """The Status panel when a question did not run or stopped early. Before the API accepted it:
    "Not started: why". After: what the run did so far, then "Stopped: why" (the run may still be
    going on the server, so it is not called "not started"). Never "Waiting for the run to start",
    which would be false."""
    lines = [line for e in events if (line := status_line(e))]
    if lines or accepted:
        return "\n".join([*lines, f"- Stopped: {reason}"])
    return f"_Not started: {reason}._"


def status_markdown(events: list[RunEvent]) -> str:
    lines = [line for e in events if (line := status_line(e))]
    return "\n".join(lines) if lines else WAITING


def citations_markdown(result: ResearchResult) -> str:
    if not result.citations:
        return "_No citations._"
    blocks = []
    for c in result.citations:
        quote = inert(c.quote.replace("\n", " ").strip())
        url = safe_url(str(c.source_url))
        link = f"[View paper]({url})" if url else "_Source link unavailable_"
        blocks.append(
            f"**[P{c.passage_id}]** {inert(c.section)}, {inert(c.document_id)}  \n"
            f"{link}  \n> {quote}"
        )
    return "\n\n".join(blocks)


def limitations_markdown(result: ResearchResult) -> str:
    return "\n".join(f"- {inert(item)}" for item in result.limitations)


def final_message(result: ResearchResult, ctx: Context | None = None) -> str:
    ctx = ctx or Context()
    match result.status:
        case RunStatus.SUCCEEDED:
            return inert(result.answer) if result.answer else messages.system_error(ctx)
        case RunStatus.ABSTAINED:
            return messages.abstained(ctx, result.answer)
        case RunStatus.BLOCKED:
            if result.refunded:
                return messages.blocked_refunded(ctx)
            return messages.blocked_used_up(ctx)
        case _:
            return messages.system_error(ctx)
