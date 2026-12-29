"""Monitoring in Terraform (dashboard, SLO, alerts): text checks, no Google call.
`terraform validate` is run separately."""

import re
from pathlib import Path

TF = Path(__file__).resolve().parents[2] / "infra" / "terraform"


def code() -> str:
    text = (TF / "monitoring.tf").read_text(encoding="utf-8")
    return "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))


def reject_pattern() -> re.Pattern[str]:
    """The regular expression of the rejection metric's filter, with the real code list."""
    text = code()
    codes = re.search(r"final_answer_codes\s*=\s*\[([^\]]*)\]", text)
    assert codes
    joined = "|".join(re.findall(r'"([a-z_]+)"', codes[1]))
    raw = re.search(r'jsonPayload\.event =~ \\"(\^agent hook denied.*?)\\"', text)
    assert raw
    return re.compile(raw[1].replace('${join("|", local.final_answer_codes)}', joined))


def label_pattern() -> re.Pattern[str]:
    text = code()
    codes = re.search(r"final_answer_codes\s*=\s*\[([^\]]*)\]", text)
    assert codes
    joined = "|".join(re.findall(r'"([a-z_]+)"', codes[1]))
    return re.compile(rf"code=({joined})")


def test_one_code_line_counts_under_that_code() -> None:
    line = "agent hook denied: code=number_not_in_quote ids=[349]"
    assert reject_pattern().search(line)
    assert label_pattern().search(line)[1] == "number_not_in_quote"  # type: ignore[index]


def test_two_codes_line_counts_once_under_its_first_code() -> None:
    line = "agent hook denied: code=quote_not_verbatim,number_not_in_quote ids=[579, 606]"
    assert reject_pattern().search(line)
    assert label_pattern().search(line)[1] == "quote_not_verbatim"  # type: ignore[index]


def test_a_line_that_must_not_match_does_not() -> None:
    for line in (
        "agent hook denied: code=some_other_code ids=[1]",  # a code outside the five
        "agent hook denied: code=other,number_not_in_quote ids=[1]",  # first code is not one of five
        "agent hook denied: code=number_not_in_quote_x ids=[1]",  # longer word
        "agent hook allowed: code=number_not_in_quote",
        "something: agent hook denied: code=number_not_in_quote",  # not at the start
    ):
        assert not reject_pattern().search(line), line


def test_the_speed_limit_is_the_after_p95_rounded_up_to_15_seconds() -> None:
    after_p95 = 73.11  # docs/results/gcp-trace-after-v1.md
    t = int(re.search(r"slow_threshold_s\s*=\s*(\d+)", code())[1])  # type: ignore[index]
    assert t % 15 == 0 and t >= 60 and after_p95 <= t < after_p95 + 15
    assert t == 75


def test_two_slos_on_one_custom_service_over_28_days_for_agentic_questions() -> None:
    text = code()
    assert 'service_id   = "lifesci-questions"' in text
    assert text.count("rolling_period_days = 28") == 2
    assert text.count("goal                = 0.95") == 2
    assert 'metric.labels.mode = \\"agentic\\"' in text
    assert "distribution_cut" in text and "good_total_ratio" in text


def test_the_uptime_check_uses_health_not_healthz_and_only_while_public() -> None:
    text = code()
    block = re.search(r'resource "google_monitoring_uptime_check_config" "ui_health" \{(.*?)\n\}', text, re.DOTALL)
    assert block
    body = block[1]
    assert 'path           = "/health"' in body and "/healthz" not in body
    assert 'period           = "900s"' in body and 'timeout          = "60s"' in body
    assert "count = local.deploy_apps && var.ui_public ? 1 : 0" in body
    assert len(re.findall(r'"(USA_VIRGINIA|EUROPE|ASIA_PACIFIC)"', body)) == 3
    alert = re.search(r'"app_down" \{(.*?)\n\}(?:\n|$)', text, re.DOTALL)
    assert alert and "var.ui_public ? 1 : 0" in alert[1]
    assert "threshold_value = 1" in alert[1] and "REDUCE_COUNT_FALSE" in alert[1]


def test_the_three_new_alerts_say_what_to_do_and_point_to_the_runbook() -> None:
    text = code()
    for name in ("failed_or_blocked", "slow_questions", "app_down"):
        block = re.search(rf'"google_monitoring_alert_policy" "{name}" \{{(.*?)\n\}}(?:\n|$)', text, re.DOTALL)
        assert block, name
        assert "documentation {" in block[1] and "First:" in block[1] and "runbook_note" in block[1]
    assert "When an alert arrives" in text


def test_the_kept_alerts_and_the_budget_are_still_there() -> None:
    text = code()
    assert '"google_monitoring_alert_policy" "server_errors"' in text
    assert '"google_monitoring_alert_policy" "log_events"' in text
    assert '"google_billing_budget" "monthly"' in text
    for key in ("kill_switch", "cap_reached", "screening_down"):
        assert key in text


def test_dashboard_legends_are_real_words_and_titles_have_units() -> None:
    text = code()
    for word in ('"Answered"', '"Declined"', '"Blocked"', '"Failed"'):
        assert word in text
    assert "by status" not in text and "by code" not in text
    assert "milliseconds" in text and "US dollars" in text
