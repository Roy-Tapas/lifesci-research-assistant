# Log retention, alerts and the budget. Anthropic spend is not visible here: set the monthly cap
# and its 50% and 80% emails in the Anthropic console (runbook step).

# ---- logs: short retention, because Cloud Run request logs hold client IP addresses (ADR 0019).
resource "google_logging_project_bucket_config" "default" {
  project        = var.project_id
  location       = "global"
  bucket_id      = "_Default"
  retention_days = var.log_retention_days

  depends_on = [google_project_service.apis]
}

# Do not store successful or client-error request logs at all (they hold the client address).
# Server errors (5xx) are kept for the alerts and for debugging.
resource "google_logging_project_exclusion" "request_logs" {
  name        = "drop-non-5xx-request-logs"
  description = "Request logs hold client IP addresses; keep only server errors"
  filter      = "log_id(\"run.googleapis.com/requests\") AND httpRequest.status < 500"

  depends_on = [google_project_service.apis]
}

# ---- notifications
resource "google_monitoring_notification_channel" "email" {
  count = var.alert_email == "" ? 0 : 1

  display_name = "LifeSci alerts"
  type         = "email"
  labels       = { email_address = var.alert_email }

  depends_on = [google_project_service.apis]
}

locals {
  channels = [for c in google_monitoring_notification_channel.email : c.id]
}

# ---- 5xx from any service
resource "google_monitoring_alert_policy" "server_errors" {
  display_name = "LifeSci: server errors (5xx)"
  combiner     = "OR"

  conditions {
    display_name = "More than 5 server errors in 5 minutes"
    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND metric.type = \"run.googleapis.com/request_count\" AND metric.labels.response_code_class = \"5xx\" AND resource.labels.service_name = starts_with(\"lifesci-\")"
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      duration        = "0s"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.service_name"]
      }
    }
  }

  notification_channels = local.channels

  depends_on = [google_project_service.apis]
}

# ---- events from our own structured logs (core.logs: fixed words, no user text)
resource "google_logging_metric" "kill_switch" {
  name        = "lifesci_kill_switch_refusals"
  description = "Questions refused because the kill switch is on"
  filter      = "resource.type = \"cloud_run_revision\" AND jsonPayload.event = \"question refused\" AND jsonPayload.code = \"kill_switch\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_logging_metric" "cap_reached" {
  name        = "lifesci_cap_refusals"
  description = "Questions refused because a daily spend or question cap was reached"
  filter      = "resource.type = \"cloud_run_revision\" AND jsonPayload.event = \"question refused\" AND jsonPayload.code = (\"spend_cap\" OR \"pool_limit\" OR \"link_limit\")"

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_logging_metric" "screening_down" {
  name        = "lifesci_screening_unavailable"
  description = "Model Armor gave no verdict (the question or answer was not released)"
  filter      = "resource.type = \"cloud_run_revision\" AND jsonPayload.event : \"screening unavailable\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_monitoring_alert_policy" "log_events" {
  for_each = {
    kill_switch = {
      name      = "LifeSci: kill switch is on and refusing questions"
      metric    = google_logging_metric.kill_switch.name
      threshold = 0
    }
    cap_reached = {
      name      = "LifeSci: a daily cap was reached"
      metric    = google_logging_metric.cap_reached.name
      threshold = 0
    }
    screening_down = {
      name      = "LifeSci: Model Armor is unavailable (3 or more in 10 minutes)"
      metric    = google_logging_metric.screening_down.name
      threshold = 2
    }
  }

  display_name = each.value.name
  combiner     = "OR"

  conditions {
    display_name = each.value.name
    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND metric.type = \"logging.googleapis.com/user/${each.value.metric}\""
      comparison      = "COMPARISON_GT"
      threshold_value = each.value.threshold
      duration        = "0s"

      aggregations {
        alignment_period     = "600s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
      }
    }
  }

  notification_channels = local.channels

  depends_on = [google_project_service.apis]
}

# ---- budget for the Google Cloud part (needs billing_account)
resource "google_billing_budget" "monthly" {
  count = var.billing_account == "" ? 0 : 1

  billing_account = var.billing_account
  display_name    = "LifeSci monthly (Google Cloud only)"

  budget_filter {
    projects = ["projects/${local.project_number}"]
  }

  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.budget_usd)
    }
  }

  dynamic "threshold_rules" {
    for_each = [0.5, 0.8, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }

  all_updates_rule {
    monitoring_notification_channels = local.channels
    disable_default_iam_recipients   = false
  }

  depends_on = [google_project_service.apis]
}

# ---- the "LifeSci agent" dashboard and the metrics it reads (ADR 0029). Always on, separate from
# var.agent_tracing. The SLO and the three added alerts are further down in this file.
#
# These metrics count only from the moment they exist. They are made from the api's own
# structured line "run finished" (status, mode, latency_ms, cost_usd) and the agent's "agent hook
# denied" line. The ui logs "run finished" too, so every filter names service "api": otherwise
# each run would be counted twice. No label holds a run id, a visitor, a link or free text: the
# labels are the fixed words status, mode and the five final-answer reason codes.
locals {
  run_finished_filter = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"lifesci-api\" AND jsonPayload.service = \"api\" AND jsonPayload.event = \"run finished\""
  # The codes that reject a final answer (hooks.py, core/gates.py).
  final_answer_codes = ["number_not_in_quote", "quote_not_verbatim", "quote_too_short", "tag_citation_mismatch", "review_required"]
  # Milliseconds: one second steps up to 5 s, fine between 5 and 120 s, then coarse.
  latency_bounds = [1000, 2000, 3000, 4000, 5000, 7500, 10000, 12500, 15000, 17500, 20000, 25000, 30000, 35000, 40000, 45000, 50000, 60000, 70000, 80000, 90000, 100000, 110000, 120000, 150000, 200000, 300000]
  cost_bounds    = [0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.75, 1]
}

resource "google_logging_metric" "runs_finished" {
  name        = "lifesci_runs_finished"
  description = "Finished questions, by final status and mode (from the api's run finished line)"
  filter      = local.run_finished_filter

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key         = "status"
      value_type  = "STRING"
      description = "succeeded, abstained, blocked or failed"
    }
    labels {
      key         = "mode"
      value_type  = "STRING"
      description = "baseline or agentic"
    }
  }
  label_extractors = {
    status = "EXTRACT(jsonPayload.status)"
    mode   = "EXTRACT(jsonPayload.mode)"
  }
}

resource "google_logging_metric" "run_latency" {
  name        = "lifesci_run_latency_ms"
  description = "Time from started_at to the final status, in ms, measured in the api"
  filter      = "${local.run_finished_filter} AND jsonPayload.latency_ms >= 0"

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "ms"
    labels {
      key         = "status"
      value_type  = "STRING"
      description = "succeeded, abstained, blocked or failed"
    }
    labels {
      key         = "mode"
      value_type  = "STRING"
      description = "baseline or agentic"
    }
  }
  value_extractor = "EXTRACT(jsonPayload.latency_ms)"
  label_extractors = {
    status = "EXTRACT(jsonPayload.status)"
    mode   = "EXTRACT(jsonPayload.mode)"
  }
  bucket_options {
    explicit_buckets {
      bounds = local.latency_bounds
    }
  }
}

resource "google_logging_metric" "run_cost" {
  name        = "lifesci_run_cost_usd"
  description = "The run's total cost in US dollars (all calls, earlier attempts included)"
  filter      = "${local.run_finished_filter} AND jsonPayload.cost_usd >= 0"

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "1"
    labels {
      key         = "mode"
      value_type  = "STRING"
      description = "baseline or agentic"
    }
  }
  value_extractor = "EXTRACT(jsonPayload.cost_usd)"
  label_extractors = {
    mode = "EXTRACT(jsonPayload.mode)"
  }
  bucket_options {
    explicit_buckets {
      bounds = local.cost_bounds
    }
  }
}

resource "google_logging_metric" "final_answer_rejected" {
  name        = "lifesci_final_answer_rejected"
  description = "The agent's hooks rejected a final answer (one of five reason codes). A line with two codes joined by a comma counts once, under its first code."
  filter      = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"lifesci-agent\" AND jsonPayload.service = \"agent\" AND jsonPayload.event =~ \"^agent hook denied: code=(${join("|", local.final_answer_codes)})([ ,]|$)\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    labels {
      key         = "code"
      value_type  = "STRING"
      description = "the reason code"
    }
  }
  label_extractors = {
    code = "REGEXP_EXTRACT(jsonPayload.event, \"code=(${join("|", local.final_answer_codes)})\")"
  }
}

locals {
  metric_prefix = "metric.type = \"logging.googleapis.com/user"
  run_series = {
    count   = "${local.metric_prefix}/${google_logging_metric.runs_finished.name}\" AND resource.type = \"cloud_run_revision\""
    latency = "${local.metric_prefix}/${google_logging_metric.run_latency.name}\" AND resource.type = \"cloud_run_revision\""
    cost    = "${local.metric_prefix}/${google_logging_metric.run_cost.name}\" AND resource.type = \"cloud_run_revision\""
    denied  = "${local.metric_prefix}/${google_logging_metric.final_answer_rejected.name}\" AND resource.type = \"cloud_run_revision\""
  }
  run_service_filter = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = starts_with(\"lifesci-\")"

  # Response time and cost are drawn as bars: with one or two questions an hour, a line chart has
  # one point and looks empty. Each legend entry is the real word (answered, declined, ...).
  status_sets = [
    for st in [["succeeded", "Answered"], ["abstained", "Declined"], ["blocked", "Blocked"], ["failed", "Failed"]] : {
      label  = st[1], filter = "${local.run_series.count} AND metric.labels.status = \"${st[0]}\"", aligner = "ALIGN_SUM", reducer = "REDUCE_SUM",
      period = "3600s", group = [], kind = "STACKED_BAR"
    }
  ]
  code_sets = [
    for c in local.final_answer_codes : {
      label  = c, filter = "${local.run_series.denied} AND metric.labels.code = \"${c}\"", aligner = "ALIGN_SUM", reducer = "REDUCE_SUM",
      period = "3600s", group = [], kind = "STACKED_BAR"
    }
  ]

  # one chart = one title (with its unit) and one or more data sets
  dashboard_charts = [
    {
      title = "Questions per hour (count)"
      sets = [{
        label  = "questions", filter = local.run_series.count, aligner = "ALIGN_SUM", reducer = "REDUCE_SUM",
        period = "3600s", group = [], kind = "STACKED_BAR"
      }]
    },
    {
      title = "Response time, typical question (P50, milliseconds)"
      sets = [
        { label = "P50", filter = local.run_series.latency, aligner = "ALIGN_DELTA", reducer = "REDUCE_PERCENTILE_50", period = "3600s", group = [], kind = "STACKED_BAR" },
      ]
    },
    {
      title = "Response time, slow end (P95, milliseconds)"
      sets = [
        { label = "P95", filter = local.run_series.latency, aligner = "ALIGN_DELTA", reducer = "REDUCE_PERCENTILE_95", period = "3600s", group = [], kind = "STACKED_BAR" },
      ]
    },
    {
      title = "Questions by outcome per hour (count)"
      sets  = local.status_sets
    },
    {
      title = "Rejected final answers per hour, by reason code (count)"
      sets  = local.code_sets
    },
    {
      title = "Cost per question, mean (US dollars)"
      sets = [
        { label = "mean cost", filter = local.run_series.cost, aligner = "ALIGN_DELTA", reducer = "REDUCE_MEAN", period = "3600s", group = [], kind = "STACKED_BAR" },
      ]
    },
    {
      title = "Cost per question, slow end (P95, US dollars)"
      sets = [
        { label = "P95 cost", filter = local.run_series.cost, aligner = "ALIGN_DELTA", reducer = "REDUCE_PERCENTILE_95", period = "3600s", group = [], kind = "STACKED_BAR" },
      ]
    },
    {
      title = "Questions per day (count; multiply by the mean cost for the day; exact spend: api.admin --remote stats)"
      sets = [{
        label  = "questions", filter = local.run_series.count, aligner = "ALIGN_SUM", reducer = "REDUCE_SUM",
        period = "86400s", group = [], kind = "STACKED_BAR"
      }]
    },
    {
      title = "Server errors (5xx) per service (count)"
      sets = [{
        label   = "${"$"}{resource.labels.service_name}", filter = "metric.type = \"run.googleapis.com/request_count\" AND metric.labels.response_code_class = \"5xx\" AND ${local.run_service_filter}",
        aligner = "ALIGN_SUM", reducer = "REDUCE_SUM", period = "300s", group = ["resource.label.service_name"], kind = "STACKED_BAR"
      }]
    },
    {
      title = "Running instances per service (count)"
      sets = [{
        label   = "${"$"}{resource.labels.service_name}", filter = "metric.type = \"run.googleapis.com/container/instance_count\" AND ${local.run_service_filter}",
        aligner = "ALIGN_MAX", reducer = "REDUCE_SUM", period = "60s", group = ["resource.label.service_name"], kind = "LINE"
      }]
    },
    {
      title = "CPU use per service (fraction of the limit, P95 of containers)"
      sets = [{
        label   = "${"$"}{resource.labels.service_name}", filter = "metric.type = \"run.googleapis.com/container/cpu/utilizations\" AND ${local.run_service_filter}",
        aligner = "ALIGN_DELTA", reducer = "REDUCE_PERCENTILE_95", period = "60s", group = ["resource.label.service_name"], kind = "LINE"
      }]
    },
    {
      title = "Memory use per service (fraction of the limit, P95 of containers)"
      sets = [{
        label   = "${"$"}{resource.labels.service_name}", filter = "metric.type = \"run.googleapis.com/container/memory/utilizations\" AND ${local.run_service_filter}",
        aligner = "ALIGN_DELTA", reducer = "REDUCE_PERCENTILE_95", period = "60s", group = ["resource.label.service_name"], kind = "LINE"
      }]
    },
  ]
}

resource "google_monitoring_dashboard" "agent" {
  dashboard_json = jsonencode({
    displayName = "LifeSci agent"
    gridLayout = {
      columns = 2
      widgets = [
        for chart in local.dashboard_charts : {
          title = chart.title
          xyChart = {
            dataSets = [
              for set in chart.sets : {
                plotType           = set.kind
                legendTemplate     = set.label
                minAlignmentPeriod = set.period
                timeSeriesQuery = {
                  timeSeriesFilter = {
                    filter = set.filter
                    aggregation = {
                      alignmentPeriod    = set.period
                      perSeriesAligner   = set.aligner
                      crossSeriesReducer = set.reducer
                      groupByFields      = set.group
                    }
                  }
                }
              }
            ]
            yAxis = { scale = "LINEAR" }
          }
        }
      ]
    }
  })

  depends_on = [google_project_service.apis]
}

# ---- the service level objectives ("LifeSci questions"), 28 rolling days, agentic questions only.
#
# T is the P95 measured on Google Cloud after the speed fixes (73.1 s, docs/results/
# gcp-trace-after-v1.md), rounded UP to the next 15 seconds: 75 s. It is not below 60 s. The
# 30-second goal (AC-04) is a separate goal and is NOT met; this is not a promise to meet it.
# With a few questions a day, one bad run moves the number a lot, so this is a target to watch,
# not proof. Both SLOs read the metrics above; no new logging system.
locals {
  slow_threshold_s   = 75
  slo_mode_filter    = "metric.labels.mode = \"agentic\""
  slo_count_filter   = "${local.run_series.count} AND ${local.slo_mode_filter}"
  slo_latency_filter = "${local.run_series.latency} AND ${local.slo_mode_filter}"
}

resource "google_monitoring_custom_service" "questions" {
  service_id   = "lifesci-questions"
  display_name = "LifeSci questions"

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_slo" "speed" {
  service             = google_monitoring_custom_service.questions.service_id
  slo_id              = "speed-p95"
  display_name        = "95% of questions finish within ${local.slow_threshold_s} seconds (28 days)"
  goal                = 0.95
  rolling_period_days = 28

  request_based_sli {
    distribution_cut {
      distribution_filter = local.slo_latency_filter
      range {
        max = local.slow_threshold_s * 1000
      }
    }
  }
}

resource "google_monitoring_slo" "completion" {
  service             = google_monitoring_custom_service.questions.service_id
  slo_id              = "completion"
  display_name        = "95% of questions end as answered or declined, not failed or blocked (28 days)"
  goal                = 0.95
  rolling_period_days = 28

  request_based_sli {
    good_total_ratio {
      good_service_filter  = "${local.slo_count_filter} AND metric.labels.status = one_of(\"succeeded\", \"abstained\")"
      total_service_filter = local.slo_count_filter
    }
  }
}

# ---- three more alerts. Traffic is low, so plain counts, not burn rates. Each text says what
# happened and what to do first, and points to the runbook.
resource "google_logging_metric" "slow_runs" {
  name        = "lifesci_slow_runs"
  description = "Questions that took longer than ${local.slow_threshold_s} seconds (the SLO limit T), from the api's run finished line"
  filter      = "${local.run_finished_filter} AND jsonPayload.latency_ms > ${local.slow_threshold_s * 1000}"

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

locals {
  runbook_note = "Runbook: docs/deploy-runbook.md, section \"When an alert arrives\"."
}

resource "google_monitoring_alert_policy" "failed_or_blocked" {
  display_name = "LifeSci: 2 or more failed or blocked questions in 1 hour"
  combiner     = "OR"

  conditions {
    display_name = "More than 1 failed or blocked question in 1 hour"
    condition_threshold {
      filter          = "${local.run_series.count} AND metric.labels.status = one_of(\"failed\", \"blocked\")"
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "0s"

      aggregations {
        alignment_period     = "3600s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
      }
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = "Two or more questions ended as failed or blocked within one hour.\n\nFirst: open the dashboard LifeSci agent, chart \"Questions by outcome per hour\", and look at the agent and api logs of that hour for the reason.\n\n${local.runbook_note}"
  }

  notification_channels = local.channels

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_alert_policy" "slow_questions" {
  display_name = "LifeSci: 3 or more questions slower than ${local.slow_threshold_s} s in 6 hours"
  combiner     = "OR"

  conditions {
    display_name = "More than 2 questions slower than ${local.slow_threshold_s} seconds in 6 hours"
    condition_threshold {
      filter          = "metric.type = \"logging.googleapis.com/user/${google_logging_metric.slow_runs.name}\" AND resource.type = \"cloud_run_revision\""
      comparison      = "COMPARISON_GT"
      threshold_value = 2
      duration        = "0s"

      aggregations {
        alignment_period     = "21600s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
      }
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = "Three or more questions took longer than ${local.slow_threshold_s} seconds within 6 hours. A cold start of the agent can cost about a minute, so one slow run alone is not a fault.\n\nFirst: open the dashboard LifeSci agent, chart \"Response time, slow end (P95)\", then the Trace Explorer for the slow runs.\n\n${local.runbook_note}"
  }

  notification_channels = local.channels

  depends_on = [google_project_service.apis]
}

# The ui /health check: the handler returns a fixed {"status": "ok"} and calls neither the api
# nor Claude (apps/ui/src/ui/web.py). Only while the ui is public, so a paused demo raises no
# false alarm. Every 15 minutes from 3 locations (about 8,600 runs a month, far inside the free
# 1 million). The timeout (60 s, the most Google allows) covers a cold start.
resource "google_monitoring_uptime_check_config" "ui_health" {
  count = local.deploy_apps && var.ui_public ? 1 : 0

  display_name     = "LifeSci ui /health"
  period           = "900s"
  timeout          = "60s"
  selected_regions = ["USA_VIRGINIA", "EUROPE", "ASIA_PACIFIC"]

  http_check {
    path           = "/health"
    port           = 443
    use_ssl        = true
    validate_ssl   = true
    request_method = "GET"
  }

  content_matchers {
    content = "\"ok\""
    matcher = "CONTAINS_STRING"
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = trimprefix(google_cloud_run_v2_service.app["ui"].uri, "https://")
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_alert_policy" "app_down" {
  count = local.deploy_apps && var.ui_public ? 1 : 0

  display_name = "LifeSci: the app is down (ui /health fails in 2 of 3 places)"
  combiner     = "OR"

  conditions {
    display_name = "The ui /health check fails from at least 2 of 3 locations"
    condition_threshold {
      filter          = "metric.type = \"monitoring.googleapis.com/uptime_check/check_passed\" AND metric.labels.check_id = \"${google_monitoring_uptime_check_config.ui_health[0].uptime_check_id}\" AND resource.type = \"uptime_url\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "0s"

      aggregations {
        alignment_period     = "1200s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.*"]
      }
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = "The public page did not answer /health from at least 2 of 3 places.\n\nFirst: open the ui address yourself, then check the Cloud Run service lifesci-ui (a bad deploy: roll back with scripts/deploy/rollback.ps1 -Service ui).\n\n${local.runbook_note}"
  }

  notification_channels = local.channels

  depends_on = [google_project_service.apis]
}
