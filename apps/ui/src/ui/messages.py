"""What the visitor reads (ADR 0019, "Visitor messages"). The wording is the ADR's, word for word.

Plain and polite, never an error code, and a shared limit is never put as the visitor's fault. The
reset time is a <time> tag: the page's script shows it in the visitor's own time zone, and the
text inside is the UTC fallback. Numbers come from the allowance the API reports; the defaults are
the ADR's (5 questions a day, 2 refunded blocked answers).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.gates import ABSTAIN_MESSAGES, INSUFFICIENT_EVIDENCE_MESSAGE

GITHUB_URL = "https://github.com/Roy-Tapas/lifesci-research-intelligence-local"
LINKEDIN_URL = "https://www.linkedin.com/in/troy2023"
DEFAULT_PUBLIC_LIMIT = 5
DEFAULT_REFUND_MAX = 2
LEAVE_LINK_PATH = "/ui/public"


def link(url: str, text: str) -> str:
    """An external link that opens in a new tab."""
    return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{text}</a>'


GITHUB = link(GITHUB_URL, "GitHub")
LINKEDIN = link(LINKEDIN_URL, "LinkedIn")
PUBLIC_DEMO = f'<a href="{LEAVE_LINK_PATH}">public demo</a>'


def next_utc_midnight(now: datetime) -> datetime:
    return (now.astimezone(UTC) + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def time_tag(moment: datetime) -> str:
    """The reset instant. The script rewrites the text into the visitor's time zone."""
    utc = moment.astimezone(UTC)
    return (
        f'<time class="ls-time" datetime="{utc.strftime("%Y-%m-%dT%H:%M:%SZ")}">'
        f"{utc.strftime('%H:%M')} UTC</time>"
    )


@dataclass(frozen=True)
class Context:
    """Numbers and the reset instant for the wording. Defaults are the ADR's."""

    limit: int = DEFAULT_PUBLIC_LIMIT
    left: int | None = None
    reset: datetime | None = None
    refund_max: int = DEFAULT_REFUND_MAX
    is_link: bool = False

    def when(self) -> str:
        return time_tag(self.reset or next_utc_midnight(datetime.now(UTC)))


NOTICE_LINE = (
    "Please don't enter personal health information. Questions are sent to Anthropic's Claude."
)
ABOUT_LABEL = "About this demo"


def about_details(ctx: Context, *, cloudflare: bool) -> str:
    """The text behind "About this demo". The limit and the reset time come from the live
    allowance (Context), never from fixed text."""
    allowance = (
        f"This link allows {ctx.limit} questions a day."
        if ctx.is_link
        else f"You can ask {ctx.limit} questions a day."
    )
    check = " A short check by Cloudflare confirms you're a person." if cloudflare else ""
    return (
        "This is a free personal demo with a daily budget. "
        f"{allowance} Limits reset at {ctx.when()}.{check} "
        "A small cookie keeps your questions private to you."
    )


ABOUT_BODY_ID = "ls-about-body"


def notice(ctx: Context, *, cloudflare: bool) -> str:
    """The one small line under the question box. "About this demo" is a link-style <button>
    (closed by default; Enter and Space open it, Escape closes it; aria-expanded says which).
    Its text floats over the chat when open (absolute, opening upward), so the question box and
    the send button never move. The page script (ui.web) does the toggling."""
    return (
        f'<div class="ls-about-line">{NOTICE_LINE} '
        f'<button type="button" class="ls-about-btn" aria-expanded="false" '
        f'aria-controls="{ABOUT_BODY_ID}">{ABOUT_LABEL}</button></div>'
        f'<div id="{ABOUT_BODY_ID}" class="ls-about-body" role="region" '
        f'aria-label="{ABOUT_LABEL}" hidden>{about_details(ctx, cloudflare=cloudflare)}</div>'
    )


def allowance_line(ctx: Context, status: str) -> str:
    """The small always-visible line."""
    if status == "paused":
        return "The demo is paused for now."
    if status in ("link_expired", "link_revoked", "link_unavailable"):
        return "This link can't be used."
    if status == "shared_limit":
        return f"The demo has reached its shared limit for today. It opens again after {ctx.when()}."
    left = "-" if ctx.left is None else str(ctx.left)
    return (
        f"Questions left today: <b>{left} of {ctx.limit}</b>. Resets at {ctx.when()}."
    )


def visitor_limit(c: Context) -> str:
    return (
        f"You've used your {c.limit} questions for today. This is a free personal demo with a "
        "daily budget, so each visitor gets a few questions a day to keep it open for everyone. "
        f"Your earlier answers are still here. You'll have {c.limit} more after {c.when()}. "
        f"Meanwhile, you can read about the project on {GITHUB} or {LINKEDIN}."
    )


def network_limit(c: Context) -> str:
    return (
        "Several people on your network have already used the demo today, so the limit shared "
        "by your network has been reached. This isn't anything you did. Your earlier answers "
        f"are still here. It opens again after {c.when()}. Meanwhile, you can read about the "
        f"project on {GITHUB} or {LINKEDIN}."
    )


def public_shared(c: Context) -> str:
    return (
        "The demo has reached its shared limit for today. It runs on a small daily budget, and "
        "it has been well used. This isn't anything you did. Your earlier answers are still "
        f"here. It opens again after {c.when()}. Meanwhile, you can read about the project on "
        f"{GITHUB} or {LINKEDIN}."
    )


def paused(_c: Context) -> str:
    return (
        "The demo is paused for now. Tapas has switched it off for maintenance or to protect "
        "the budget. Your earlier answers are still here. Please try again later, or see the "
        f"project on {GITHUB} or {LINKEDIN}."
    )


READ_MORE = f" Meanwhile, you can read about the project on {GITHUB} or {LINKEDIN}."


def _links_tail(c: Context) -> str:
    return (
        "Links have a time and question limit to keep the demo's cost under control. "
        f"Please ask Tapas for a new or renewed link, or try the {PUBLIC_DEMO}, which has "
        f"{DEFAULT_PUBLIC_LIMIT} free questions a day."
    )


def link_expired(c: Context) -> str:
    return f"This link has expired. {_links_tail(c)}{READ_MORE}"


def link_used_up(c: Context) -> str:
    return (
        f"This link has used its questions for today. {_links_tail(c)} "
        f"If it is a daily limit, it resets after {c.when()}.{READ_MORE}"
    )


def link_unusable(_c: Context) -> str:
    """Not in the ADR table: a link that was withdrawn or is not right. Polite, and it offers
    the public demo."""
    return (
        "This link can't be used. It may have been withdrawn, or it may not be quite right. "
        f"Please ask Tapas for a new link, or try the {PUBLIC_DEMO}, which has "
        f"{DEFAULT_PUBLIC_LIMIT} free questions a day."
    )


def links_shared(c: Context) -> str:
    return (
        "The shared limit for all recruiter links has been reached for today. This isn't "
        f"anything you did. It resets after {c.when()}; the public demo may still have "
        f"questions left. You can also contact Tapas through {LINKEDIN}, "
        f"or see the project on {GITHUB}."
    )


_BLOCKED = (
    "I couldn't give you an answer I could back up. Every answer must cite real passages that "
    "were retrieved for it, and this one didn't pass those checks, so it wasn't shown."
)


def blocked_refunded(_c: Context) -> str:
    return (
        f"{_BLOCKED} This didn't use up one of your questions. You can rephrase it or ask "
        "something narrower."
    )


def blocked_used_up(c: Context) -> str:
    return (
        f"{_BLOCKED} You've already had {c.refund_max} such answers today, so this question "
        f"did count toward your {c.limit}. You can rephrase it or ask something narrower."
    )


def screened(_c: Context) -> str:
    """Not in the ADR table: the question itself was flagged by the safety check (G5)."""
    return (
        "This question was stopped by the safety check, and it counted toward your questions. "
        "Please rephrase it, or ask about the indexed research literature."
    )


def busy(_c: Context) -> str:
    return (
        "The demo is busy with other questions right now. Please try again in about a minute. "
        "This didn't use up one of your questions."
    )


def system_error(c: Context) -> str:
    return (
        "Something went wrong on our side, so your question wasn't answered. It didn't count "
        f"toward your {c.limit}. Please try again in a moment."
    )


def timed_out(_c: Context) -> str:
    """The page stopped waiting. The run may still finish on the server, so say how to find out."""
    return (
        "This is taking longer than expected, so the page stopped waiting. Your question may "
        "still finish: reload this page in a minute and the answer will be here if it did."
    )


def no_answer_yet(_c: Context) -> str:
    """Shown after a question restored on reload that has no answer stored (yet)."""
    return (
        "I don't have an answer for this question yet. It may still be running. Reload this "
        "page in a minute to check."
    )


def abstained(_c: Context, text: str | None = None) -> str:
    """The server's fixed text for the abstain code, if it is one of the known texts; otherwise the
    not_enough_evidence text. Nothing else the API sends is ever shown here."""
    if text is not None and text in ABSTAIN_MESSAGES.values():
        return text
    return INSUFFICIENT_EVIDENCE_MESSAGE


def turnstile_failed(_c: Context) -> str:
    return "We couldn't confirm you're a person. Please reload the page and try again."
