locals {
  apis = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "sqladmin.googleapis.com",
    "servicenetworking.googleapis.com",
    "compute.googleapis.com",
    "cloudscheduler.googleapis.com",
    "modelarmor.googleapis.com",
    "aiplatform.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "iam.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "serviceusage.googleapis.com",
    "billingbudgets.googleapis.com",
    "storage.googleapis.com",
    "telemetry.googleapis.com",  # OTLP traces in (ADR 0029)
    "cloudtrace.googleapis.com", # reading traces back (scripts/trace_report.py --source gcp)
  ]
}

resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  service = each.key

  # Never switch an API off on destroy: other things in the project may use it.
  disable_on_destroy         = false
  disable_dependent_services = false
}

# Read from Google unless project_number is given (only for planning offline, before the Cloud
# Resource Manager API is enabled).
data "google_project" "this" {
  count      = var.project_number == "" ? 1 : 0
  project_id = var.project_id
}

locals {
  project_number = var.project_number != "" ? var.project_number : data.google_project.this[0].number
  # Two stages (docs/adr/0021). Cloud Run refuses a service or job that reads a secret with no
  # version, and three of the secrets are written by the migrate job. So stage 1 creates only that
  # job; stage 2 (deploy_stage = 2) adds the services, the other jobs and the Scheduler jobs.
  deploy_migrate = length(var.images) > 0
  deploy_apps    = length(var.images) > 0 && var.deploy_stage >= 2

  # Cloud Run's deterministic URLs: known before the services exist, so no service has to wait
  # for another to learn its address. They are also the audiences of the ID tokens.
  service_url = {
    for name in ["ui", "api", "agent", "mcp"] :
    name => "https://lifesci-${name}-${local.project_number}.${var.region}.run.app"
  }
}
