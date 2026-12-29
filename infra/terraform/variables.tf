variable "project_id" {
  description = "Google Cloud project id."
  type        = string
  default     = "your-gcp-project-id"
}

variable "region" {
  description = "Region for every regional resource."
  type        = string
  default     = "us-central1"
}

variable "project_number" {
  description = "Leave empty: it is read from Google. Set it only to run `terraform plan` offline."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- exposure

variable "ui_public" {
  description = "Let anyone on the internet open the ui service. Off by default: the demo stays private until you switch it on (scripts/go-public.ps1) and off again to pause it (scripts/pause-demo.ps1)."
  type        = bool
  default     = false
}

variable "operator_members" {
  description = "Who may call the private services for smoke tests, for example [\"user:you@example.com\"]. Goes in terraform.tfvars, which Git ignores."
  type        = list(string)
  default     = []
}

variable "embedding_permissions" {
  description = "Permissions of the custom role for embedding calls. Google's docs name aiplatform.endpoints.predict for calling a model and show a custom role with just that; they do not say it covers embeddings, so the first embedding call in the cloud proves it (docs/deploy-runbook.md)."
  type        = list(string)
  default     = ["aiplatform.endpoints.predict"]
}

variable "corpus_prefix" {
  description = "Folder in the private corpus bucket that holds the papers and checksums.json."
  type        = string
  default     = "corpus-v1"
}

variable "corpus_force_destroy" {
  description = "Only teardown.ps1 sets this (to let it delete a bucket that holds papers). Keep false."
  type        = bool
  default     = false
}

variable "corpus_files" {
  description = "How many papers the corpus has. The ingestion job stops if checksums.json lists another number."
  type        = number
  default     = 50
}

# ---------------------------------------------------------------- images

variable "images" {
  description = "Image references pinned by digest, keys api, ui, agent, mcp and ingestion. Empty means phase 1: build the foundations first, push images, then set this (scripts/deploy.ps1 writes images.auto.tfvars.json)."
  type        = map(string)
  default     = {}

  validation {
    condition     = length(var.images) == 0 || (toset(keys(var.images)) == toset(["api", "ui", "agent", "mcp", "ingestion"]))
    error_message = "images needs exactly the keys api, ui, agent, mcp and ingestion."
  }

  validation {
    condition     = alltrue([for ref in values(var.images) : can(regex("@sha256:[0-9a-f]{64}$", ref))])
    error_message = "Every image must be pinned by digest (name@sha256:...), never by tag."
  }
}

variable "deploy_stage" {
  description = "1 creates only the migrate job (it writes three secrets the services need); 2 adds the services and the other jobs. scripts/deploy/05-deploy.ps1 writes deploy_stage.auto.tfvars.json; never lower it once the services exist (the plan would delete them, and 05-deploy.ps1 refuses)."
  type        = number
  default     = 1

  validation {
    condition     = contains([1, 2], var.deploy_stage)
    error_message = "deploy_stage must be 1 or 2."
  }
}

# ---------------------------------------------------------------- limits

variable "api_max_instances" {
  description = "Replay protection for the signed assertion is in memory per api instance, so launch with exactly one (ADR 0019, deployment order)."
  type        = number
  default     = 1

  validation {
    condition     = var.api_max_instances == 1
    error_message = "api_max_instances must stay 1 until replay records move to the database (new ADR)."
  }
}

variable "agent_max_instances" {
  description = "Equal to the max_inflight_runs setting of the app (3). It also caps parallel Claude spend."
  type        = number
  default     = 3

  validation {
    condition     = var.agent_max_instances >= 1 && var.agent_max_instances <= 3
    error_message = "agent_max_instances must be between 1 and 3."
  }
}

variable "ui_max_instances" {
  type    = number
  default = 1

  validation {
    condition     = var.ui_max_instances == 1
    error_message = "ui_max_instances must stay 1: Gradio keeps each session's queue in memory; session affinity is on but only best effort (ADR 0024, ADR 0026)."
  }
}

variable "mcp_max_instances" {
  type    = number
  default = 2

  validation {
    condition     = var.mcp_max_instances >= 1 && var.mcp_max_instances <= 2
    error_message = "mcp_max_instances must be 1 or 2."
  }
}

# ---------------------------------------------------------------- database

variable "db_tier" {
  description = "Cloud SQL machine type. db-g1-small (1 vCPU, 1.7 GB) is the smallest we trust for PostgreSQL 17 with pgvector and pg_textsearch and about 800 passages; db-f1-micro (0.6 GB) is cheaper but untested and was not confirmed for this setup. Shared-core types are outside the Cloud SQL SLA. Check with: gcloud sql tiers list --project your-gcp-project-id"
  type        = string
  default     = "db-g1-small"
}

variable "db_disk_gb" {
  description = "Starting SSD size in GB (10 is the minimum)."
  type        = number
  default     = 10
}

variable "db_disk_limit_gb" {
  description = "The disk may grow by itself up to this size, and no further, so a runaway cannot grow the bill."
  type        = number
  default     = 20
}

variable "db_deletion_protection" {
  description = "Keep on. Only scripts/teardown.ps1 turns it off, after a typed confirmation."
  type        = bool
  default     = true
}

# ---------------------------------------------------------------- app

variable "claude_model" {
  type    = string
  default = "claude-sonnet-5-5"
}

variable "turnstile_site_key" {
  description = "Public Cloudflare Turnstile site key (not secret). The secret key goes in Secret Manager with scripts/deploy/03-add-secrets.ps1."
  type        = string
  default     = ""

  validation {
    condition     = var.turnstile_site_key == "" || can(regex("^[0-9]x[0-9A-Za-z_-]{10,}$", var.turnstile_site_key))
    error_message = "turnstile_site_key in terraform.tfvars is still the placeholder (or not a Turnstile site key). Create the widget in Cloudflare and paste its public site key; it starts with 0x, 1x, 2x or 3x. Or set it to \"\" to deploy with the key still missing."
  }
}

# ---------------------------------------------------------------- operations

variable "log_retention_days" {
  description = "How long logs are kept. Cloud Run request logs hold client IP addresses, so keep this short (ADR 0019)."
  type        = number
  default     = 7

  validation {
    condition     = var.log_retention_days >= 1 && var.log_retention_days <= 30
    error_message = "log_retention_days must be 1 to 30."
  }
}

variable "alert_email" {
  description = "Where alerts and budget warnings go. Empty creates the alert policies without a notification channel. Goes in terraform.tfvars."
  type        = string
  default     = ""
}

variable "billing_account" {
  description = "Billing account id (like 012345-6789AB-CDEF01) to attach a budget to. Empty skips the budget. Needs the Cloud Billing Budget API."
  type        = string
  default     = ""
}

variable "budget_usd" {
  description = "Monthly budget for the Google Cloud part. Alerts at 50%, 80% and 100%. Claude's own cost is capped in the Anthropic console, not here."
  type        = number
  default     = 60
}

variable "agent_tracing" {
  description = "Send the agent's traces to Google Cloud Trace (ADR 0029). Turns on together: the otel-collector sidecar in the agent service, the OTEL variables, CPU always allocated for the agent, and the agent's roles/telemetry.tracesWriter. Off by default. Set it in your own tfvars file."
  type        = bool
  default     = false
}
