"""The visitor messages: the ADR 0019 wording, no error codes, and the links."""

from datetime import UTC, datetime

import pytest
from ui import messages
from ui.messages import Context

CTX = Context(limit=5, left=0, reset=datetime(2026, 12, 26, 0, 0, tzinfo=UTC))
ALL = [
    messages.visitor_limit,
    messages.network_limit,
    messages.public_shared,
    messages.paused,
    messages.link_expired,
    messages.link_used_up,
    messages.link_unusable,
    messages.links_shared,
    messages.blocked_refunded,
    messages.blocked_used_up,
    messages.screened,
    messages.busy,
    messages.system_error,
    messages.abstained,
    messages.turnstile_failed,
]


@pytest.mark.parametrize("make", ALL)
def test_no_message_shows_a_code_or_a_status(make: object) -> None:
    text = make(CTX)  # type: ignore[operator]
    for bad in (
        "429",
        "403",
        "410",
        "503",
        "visitor_limit",
        "pool_limit",
        "Traceback",
        "{",
    ):
        assert bad not in text


def test_the_limit_messages_repeat_both_links_in_a_new_tab() -> None:
    for make in (
        messages.visitor_limit,
        messages.public_shared,
        messages.network_limit,
        messages.paused,
        messages.links_shared,
        messages.link_expired,
        messages.link_used_up,
    ):
        text = make(CTX)
        assert f'href="{messages.GITHUB_URL}" target="_blank"' in text
        assert f'href="{messages.LINKEDIN_URL}" target="_blank"' in text
        assert 'rel="noopener noreferrer"' in text


def test_the_reset_time_is_a_machine_readable_time_in_utc() -> None:
    assert '<time class="ls-time" datetime="2026-12-26T00:00:00Z">00:00 UTC</time>' in (
        messages.visitor_limit(CTX)
    )


def test_adr_wording_with_the_numbers_filled_in() -> None:
    assert messages.visitor_limit(CTX).startswith(
        "You've used your 5 questions for today."
    )
    assert messages.abstained(CTX) == (
        "The papers in this collection don't give enough evidence to answer that."
    )
    assert "This didn't use up one of your questions." in messages.blocked_refunded(CTX)
    assert "You've already had 2 such answers today" in messages.blocked_used_up(CTX)


def test_an_unusable_link_says_so_and_offers_the_public_demo() -> None:
    text = messages.link_unusable(CTX)
    assert text.startswith("This link can't be used.")
    assert f'href="{messages.LEAVE_LINK_PATH}"' in text and "public demo" in text


def test_the_notice_is_one_line_with_a_closed_about_button() -> None:
    text = messages.notice(CTX, cloudflare=True)
    assert text.startswith(
        '<div class="ls-about-line">Please don\'t enter personal health information. '
        "Questions are sent to Anthropic's Claude. "
    )
    assert (
        '<button type="button" class="ls-about-btn" aria-expanded="false" '
        'aria-controls="ls-about-body">About this demo</button>'
    ) in text
    body = text.split('id="ls-about-body"')[1].split(">")[0]
    assert "hidden" in body  # closed by default
    assert "<details" not in text and "<summary" not in text


def test_the_details_take_the_limit_and_reset_time_from_the_live_context() -> None:
    reset = datetime(2026, 12, 27, 0, 0, tzinfo=UTC)
    text = messages.about_details(Context(limit=7, reset=reset), cloudflare=True)
    assert text == (
        "This is a free personal demo with a daily budget. You can ask 7 questions a day. "
        f"Limits reset at {messages.time_tag(reset)}. A short check by Cloudflare confirms "
        "you're a person. A small cookie keeps your questions private to you."
    )
    assert "7 questions" in messages.notice(Context(limit=7), cloudflare=False)
    assert "5 questions" not in text


def test_the_details_without_cloudflare_and_for_a_link() -> None:
    plain = messages.about_details(CTX, cloudflare=False)
    assert "Cloudflare" not in plain and "cookie" in plain
    link = messages.about_details(Context(limit=3, is_link=True), cloudflare=False)
    assert "This link allows 3 questions a day." in link


def test_the_allowance_line_covers_every_status() -> None:
    assert "<b>0 of 5</b>" in messages.allowance_line(CTX, "open")
    assert "paused" in messages.allowance_line(CTX, "paused")
    assert "can't be used" in messages.allowance_line(CTX, "link_revoked")
    assert "shared limit" in messages.allowance_line(CTX, "shared_limit")


def test_default_reset_is_the_next_utc_midnight() -> None:
    now = datetime(2026, 12, 25, 16, 30, tzinfo=UTC)
    assert messages.next_utc_midnight(now) == datetime(2026, 12, 26, tzinfo=UTC)


def test_the_github_link_points_to_the_public_repository() -> None:
    assert messages.GITHUB_URL == "https://github.com/Roy-Tapas/lifesci-research-assistant"
