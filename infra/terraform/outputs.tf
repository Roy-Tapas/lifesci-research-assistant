output "project_id" {
  value = var.project_id
}

output "region" {
  value = var.region
}

output "artifact_registry" {
  description = "Where scripts/build-push.ps1 pushes images."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "corpus_bucket" {
  description = "Private bucket that holds the papers (scripts/07-upload-corpus.ps1 fills it)."
  value       = google_storage_bucket.corpus.name
}

output "db_instance" {
  value = google_sql_database_instance.main.name
}

output "db_private_ip" {
  description = "Private address of Cloud SQL (reachable only from inside the VPC)."
  value       = google_sql_database_instance.main.private_ip_address
}

output "db_name" {
  value = google_sql_database.app.name
}

output "db_user" {
  value = google_sql_user.app.name
}

output "model_armor_template" {
  value = local.model_armor_template
}

output "service_urls" {
  description = "Deterministic Cloud Run URLs (they also work before the services exist)."
  value       = local.service_url
}

# Read from the access binding itself, not from the variable: a targeted apply (go-public.ps1,
# pause-demo.ps1) refreshes the outputs that depend on the targeted resource, so this never shows a
# stale "false" while the ui is public.
output "ui_public" {
  description = "True while the ui has the public access binding."
  value       = length(google_cloud_run_v2_service_iam_member.ui_public) > 0
}

output "secret_ids" {
  value = sort(keys(local.secrets))
}
