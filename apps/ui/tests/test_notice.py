"""The small line under the question box and the "About this demo" button (ADR 0019, visitor
messages): one muted line, readable, closed by default, keyboard-operable, out of the layout flow
so the send button never moves, and no second counter. The page script is checked as text here and
in a real browser by scripts/ui_notice_check.py."""

import re
from datetime import UTC, datetime

from ui import app, messages, web
from ui.messages import Context
from ui.settings import UiSettings


def luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def rule(selector: str) -> str:
    """The declarations of one CSS rule of the page (selector given as it is written)."""
    match = re.search(re.escape(selector) + r" \{\{(.*?)\}\}", app.CSS.replace("{", "{{").replace("}", "}}"), re.DOTALL)
    assert match is not None, selector
    return match.group(1)


def test_the_old_long_notice_is_gone_from_the_page_and_the_line_is_the_new_one() -> None:
    line = messages.notice(Context(), cloudflare=True)
    visible = line.split('id="ls-about-body"')[0]
    assert "free personal demo" not in visible and "daily budget" not in visible
    assert "have some left" not in line and "you have" not in line.lower()
    assert visible.count("<button") == 1


def test_the_expanded_text_is_the_agreed_one_with_live_numbers() -> None:
    reset = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)
    text = messages.about_details(Context(limit=3, reset=reset), cloudflare=True)
    assert text == (
        "This is a free personal demo with a daily budget. You can ask 3 questions a day. "
        f"Limits reset at {messages.time_tag(reset)}. A short check by Cloudflare confirms "
        "you're a person. A small cookie keeps your questions private to you."
    )


def test_the_line_is_small_soft_orange_and_readable_in_both_themes() -> None:
    light = rule(".ls-about-line")
    dark = rule(".dark .ls-about-line")
    size = int(re.search(r"font-size: (\d+)px", light).group(1))  # type: ignore[union-attr]
    assert size <= 13
    color_light = re.search(r"color: (#[0-9a-fA-F]{6})", light).group(1)  # type: ignore[union-attr]
    color_dark = re.search(r"color: (#[0-9a-fA-F]{6})", dark).group(1)  # type: ignore[union-attr]
    # against the lightest page backgrounds and the lightest dark ones Gradio uses
    for background in ("#ffffff", "#f9fafb"):  # the page and the sidebar
        assert contrast(color_light, background) >= 4.5, background
    for background in ("#0b0f19", "#111827", "#0f0f11"):  # the dark page backgrounds
        assert contrast(color_dark, background) >= 4.5, background
    assert color_light != "#000000" and color_light != "#1f2937"  # not the body colour


def test_the_button_looks_like_a_link_and_shows_keyboard_focus() -> None:
    button = rule(".ls-about-btn")
    assert "underline" in button and "background: none" in button and "cursor: pointer" in button
    assert "outline" in rule(".ls-about-btn:focus-visible")
    line = rule(".ls-about-line")
    # orange text only: no box, background, border, icon or bold; the size is unchanged
    assert "font-size: 12px" in line
    for banned in ("background", "border", "font-weight", "box-shadow"):
        assert banned not in line and banned not in rule(".dark .ls-about-line")
    assert "font-weight" not in button and "bold" not in button


def test_the_open_text_floats_so_nothing_moves() -> None:
    body = rule(".ls-about-body")
    assert "position: fixed" in body  # out of the flow: nothing below or above it moves
    code = web.head_html(UiSettings())
    assert "getElementById('ls-composer')" in code and "br.top" in code  # placed above the box
    assert "max-height" in body and "overflow: auto" in body  # a phone can scroll it
    assert "display: none" in rule(".ls-about-body[hidden]")


def test_the_page_script_toggles_with_aria_and_closes_on_escape_and_outside_clicks() -> None:
    code = web.head_html(UiSettings())
    assert "aria-expanded" in code and "removeAttribute('hidden')" in code
    assert "e.key !== 'Escape'" in code and "closest('#ls-about-body')" in code
    assert code.count("function setAbout") == 1


def test_the_line_sits_under_the_question_box_and_the_chat_gets_the_space() -> None:
    """Order in the page: chat, chips, question box, then one row holding the notice line and the
    counter at its right end, then the links. The long block that used to sit between the chat and
    the box (with its own max-height) is gone."""
    import gradio as gr
    from ui.client import ApiClient
    from ui.identity import VisitorIdentity

    settings = UiSettings()
    demo = app.build_ui(ApiClient(settings), VisitorIdentity(settings))
    ids = [b.elem_id for b in demo.blocks.values() if getattr(b, "elem_id", None)]
    order = [i for i in ids if i in ("ls-chat", "ls-chips", "ls-composer", "ls-bar", "ls-notice", "ls-count", "ls-footer")]
    assert order == ["ls-chat", "ls-chips", "ls-composer", "ls-bar", "ls-notice", "ls-count", "ls-footer"]
    assert "max-height: 24vh" not in app.CSS and "ls-notice-text" not in app.CSS
    assert isinstance(demo, gr.Blocks)


def test_questions_left_today_is_the_only_counter() -> None:
    top = messages.allowance_line(Context(limit=5, left=4), "open")
    assert "Questions left today: <b>4 of 5</b>" in top
    for text in (
        messages.notice(Context(limit=5, left=4), cloudflare=True),
        messages.about_details(Context(limit=5, left=4), cloudflare=True),
    ):
        assert "left" not in text.lower()


def test_the_line_orange_is_the_lightest_that_keeps_4_5_to_1() -> None:
    color_light = re.search(r"color: (#[0-9a-fA-F]{6})", rule(".ls-about-line")).group(1)  # type: ignore[union-attr]
    color_dark = re.search(r"color: (#[0-9a-fA-F]{6})", rule(".dark .ls-about-line")).group(1)  # type: ignore[union-attr]
    assert 4.5 <= contrast(color_light, "#f9fafb") <= 4.7 and contrast(color_light, "#ffffff") >= 4.5
    assert 4.5 <= contrast(color_dark, "#0f0f11") <= 5.5  # the dark theme's real page background
    # it is orange: red clearly above green above blue, in both themes
    for color in (color_light, color_dark):
        r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
        assert r > g + 60 and g > b + 40, color
    assert luminance(color_dark) > luminance(color_light)  # a lighter orange on the dark theme
    # "About this demo" takes the same orange and stays underlined
    button = rule(".ls-about-btn")
    assert "color: inherit" in button and "text-decoration: underline" in button

