resource "google_artifact_registry_repository" "images" {
  repository_id = "lifesci"
  location      = var.region
  format        = "DOCKER"
  description   = "LifeSci images, deployed by digest"

  # Storage is billed per GB, so keep the five newest versions of each image (enough to roll back)
  # and delete anything older than 30 days.
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }

  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      older_than = "2592000s"
    }
  }

  depends_on = [google_project_service.apis]
}
