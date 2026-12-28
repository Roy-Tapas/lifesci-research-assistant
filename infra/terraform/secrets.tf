# Secret Manager secrets are created EMPTY. No value is in any file or in the state. You add the
# values yourself with scripts/deploy/03-add-secrets.ps1, which reads them without showing them.
locals {
  secrets = {
    "anthropic-api-key"     = "Anthropic API key (you type it into 03-add-secrets.ps1)"
    "database-url"          = "OWNER connection URL of the app database: the migration job only (03-add-secrets.ps1 builds it)"
    "api-database-url"      = "lifesci_api connection URL: app read/write, knowledge read-only (the migration job writes it)"
    "ingest-database-url"   = "lifesci_ingest connection URL: knowledge only (the migration job writes it)"
    "mcp-database-url"      = "Read-only lifesci_mcp connection URL (the migration job writes it)"
    "mcp-token"             = "Shared token between agent and mcp, on top of IAM (03-add-secrets.ps1 generates it)"
    "visitor-assertion-key" = "Signs the 60-second ui-to-api assertion (03-add-secrets.ps1 generates it)"
    "ui-secret"             = "Signs the ui cookies and hashes networks (03-add-secrets.ps1 generates it)"
    "turnstile-secret"      = "Cloudflare Turnstile secret key (you type it into 03-add-secrets.ps1)"
  }
}

resource "google_secret_manager_secret" "app" {
  for_each = local.secrets

  secret_id = each.key
  labels    = { app = "lifesci" }

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  depends_on = [google_project_service.apis]
}
