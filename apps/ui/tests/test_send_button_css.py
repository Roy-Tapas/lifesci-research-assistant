"""The send button's layout rules (the real-browser check is scripts/ui_send_button_check.py)."""

from ui import web
from ui.app import CSS


def test_send_button_is_centred_in_the_box_and_beside_the_text() -> None:
    assert "#ls-composer .input-container { align-items: center !important; }" in CSS
    assert "#ls-composer .submit-button { align-self: center !important;" in CSS
    assert "#ls-composer textarea { min-width: 0; flex: 1 1 0; }" in CSS
    assert "position: absolute" not in CSS.split("#ls-composer .input-container")[1][:400]


def test_enter_and_the_human_hold_still_find_the_button() -> None:
    selector = "#ls-composer .submit-button"
    assert selector in web._PAGE_JS and selector in web._TURNSTILE_JS
