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
