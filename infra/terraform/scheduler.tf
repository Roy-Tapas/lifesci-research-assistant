# Cloud Scheduler starts the maintenance jobs through the Cloud Run Jobs API with its own service
# account, which may run those two jobs and nothing else. There is no admin secret and no HTTP
# endpoint on the api for this: the api is deployed without its maintenance token, so those routes answer 404.
resource "google_cloud_scheduler_job" "maintenance" {
  for_each = local.deploy_apps ? local.maintenance : {}

  name        = "lifesci-${each.key}"
  region      = var.region
  description = each.value.description
  schedule    = each.value.schedule
  time_zone   = "Etc/UTC"

  retry_config {
    retry_count = 0
  }

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.maintenance[each.key].name}:run"

    oauth_token {
      service_account_email = google_service_account.app["scheduler"].email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.apis,
    google_cloud_run_v2_job_iam_member.scheduler,
  ]
}
