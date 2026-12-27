# One template, used for both gates: G5 (the question) and G7 (the answer). Docs:
# https://docs.cloud.google.com/model-armor/manage-templates
# Enforcement is inspect-and-block, and nothing is logged by Model Armor (no text copies).
# Sensitive Data Protection is left off: medical wording would trigger it, and it adds a second
# service. CSAM detection stays on by Google's default.
resource "google_model_armor_template" "screening" {
  location    = var.region
  template_id = "lifesci-screening"

  filter_config {
    rai_settings {
      rai_filters {
        filter_type      = "HATE_SPEECH"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "HARASSMENT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "SEXUALLY_EXPLICIT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      # Medical questions about doses and overdoses are normal here: only block high confidence.
      rai_filters {
        filter_type      = "DANGEROUS"
        confidence_level = "HIGH"
      }
    }

    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }

    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }
  }

  template_metadata {
    log_template_operations = false
    log_sanitize_operations = false
  }

  depends_on = [google_project_service.apis]
}

locals {
  model_armor_template = "projects/${var.project_id}/locations/${var.region}/templates/${google_model_armor_template.screening.template_id}"
}
