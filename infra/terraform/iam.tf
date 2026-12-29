# One service account per service and per job, each with only what it needs. No keys are created
# (the organization also forbids them): code gets tokens from the metadata server.
locals {
  accounts = {
    ui        = "Runs the ui service"
    api       = "Runs the api service"
    agent     = "Runs the agent service"
    mcp       = "Runs the mcp service"
    migrate   = "Migration job: schema, extensions and the MCP role password"
    ingest    = "Ingestion job: fetch the corpus and embed it"
    ops       = "Operator, sweep and retention jobs"
    scheduler = "Cloud Scheduler: starts the sweep and retention jobs"
  }

  # who may read which secret
  secret_readers = {
    ui_assertion  = { secret = "visitor-assertion-key", account = "ui" }
    ui_secret     = { secret = "ui-secret", account = "ui" }
    ui_turnstile  = { secret = "turnstile-secret", account = "ui" }
    api_assertion = { secret = "visitor-assertion-key", account = "api" }
    api_database  = { secret = "api-database-url", account = "api" }
    agent_key     = { secret = "anthropic-api-key", account = "agent" }
    agent_token   = { secret = "mcp-token", account = "agent" }
    mcp_database  = { secret = "mcp-database-url", account = "mcp" }
    mcp_token     = { secret = "mcp-token", account = "mcp" }
    migrate_db    = { secret = "database-url", account = "migrate" }
    ingest_db     = { secret = "ingest-database-url", account = "ingest" }
    ops_db        = { secret = "api-database-url", account = "ops" }
  }
}

resource "google_service_account" "app" {
  for_each = local.accounts

  account_id   = "lifesci-${each.key}"
  display_name = "LifeSci ${each.key}"
  description  = each.value

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "readers" {
  for_each = local.secret_readers

  secret_id = google_secret_manager_secret.app[each.value.secret].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.app[each.value.account].email}"
}

# The migration job stores the three limited roles' URLs: it may add a version to those secrets and
# list their versions (no values), and nothing else. Only it reads the owner URL.
locals {
  role_secrets = ["mcp-database-url", "api-database-url", "ingest-database-url"]
}

resource "google_secret_manager_secret_iam_member" "migrate_adds" {
  for_each = toset(local.role_secrets)

  secret_id = google_secret_manager_secret.app[each.key].id
  role      = "roles/secretmanager.secretVersionAdder"
  member    = "serviceAccount:${google_service_account.app["migrate"].email}"
}

resource "google_secret_manager_secret_iam_member" "migrate_lists" {
  for_each = toset(local.role_secrets)

  secret_id = google_secret_manager_secret.app[each.key].id
  role      = "roles/secretmanager.viewer"
  member    = "serviceAccount:${google_service_account.app["migrate"].email}"
}

# Model Armor: only the api screens text.
resource "google_project_iam_member" "api_model_armor" {
  project = var.project_id
  role    = "roles/modelarmor.user"
  member  = "serviceAccount:${google_service_account.app["api"].email}"
}

# Vertex AI embeddings: the mcp service (query embedding) and the ingestion job. A custom role
# with only the permissions in var.embedding_permissions, in place of the broad predefined Vertex AI user role (which
# also lets a caller list endpoints and change publisher-model settings).
resource "google_project_iam_custom_role" "embedding_caller" {
  role_id     = "lifesciEmbeddingCaller"
  title       = "LifeSci embedding caller"
  description = "Calls Google embedding models and nothing else."
  permissions = var.embedding_permissions
  stage       = "GA"

  depends_on = [google_project_service.apis]
}

resource "google_project_iam_member" "vertex_users" {
  for_each = toset(["mcp", "ingest"])

  project = var.project_id
  role    = google_project_iam_custom_role.embedding_caller.id
  member  = "serviceAccount:${google_service_account.app[each.key].email}"
}

# Invoker chain: ui -> api -> agent -> mcp. Nothing else may call the private services.
resource "google_cloud_run_v2_service_iam_member" "invokers" {
  for_each = local.deploy_apps ? {
    api   = { service = "api", account = "ui" }
    agent = { service = "agent", account = "api" }
    mcp   = { service = "mcp", account = "agent" }
  } : {}

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app[each.value.service].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.app[each.value.account].email}"
}

# The operator (you) may call every service, for smoke tests through your own login.
resource "google_cloud_run_v2_service_iam_member" "operator" {
  for_each = local.deploy_apps ? {
    for pair in setproduct(["ui", "api", "agent", "mcp"], var.operator_members) :
    "${pair[0]}-${pair[1]}" => { service = pair[0], member = pair[1] }
  } : {}

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app[each.value.service].name
  role     = "roles/run.invoker"
  member   = each.value.member
}

# The ONLY public door, and only while ui_public is true.
resource "google_cloud_run_v2_service_iam_member" "ui_public" {
  count = local.deploy_apps && var.ui_public ? 1 : 0

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app["ui"].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Scheduler may start the two maintenance jobs and nothing else.
resource "google_cloud_run_v2_job_iam_member" "scheduler" {
  for_each = local.deploy_apps ? toset(["sweep", "retention"]) : toset([])

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_job.maintenance[each.key].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.app["scheduler"].email}"
}

# Cloud Trace: the agent's service account may write trace spans and nothing else (the collector
# sidecar sends them as this account). Only while var.agent_tracing is on.
resource "google_project_iam_member" "agent_traces_writer" {
  count = var.agent_tracing ? 1 : 0

  project = var.project_id
  role    = "roles/telemetry.tracesWriter"
  member  = "serviceAccount:${google_service_account.app["agent"].email}"

  depends_on = [google_project_service.apis]
}
