# The papers. They are never in Git or in an image: the cloud ingestion job copies exactly the
# files you ingested locally from this private bucket and checks every checksum, so the cloud
# database holds the same passages as the local one. About 6 MB, so storage is a few cents a year.
resource "google_storage_bucket" "corpus" {
  name     = "${var.project_id}-corpus"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  storage_class               = "STANDARD"

  # Keep old versions of an overwritten paper for 30 days, so a bad upload can be undone.
  versioning {
    enabled = true
  }
  lifecycle_rule {
    condition {
      num_newer_versions         = 2
      days_since_noncurrent_time = 30
    }
    action {
      type = "Delete"
    }
  }

  # Papers are the corpus of record for the demo: refuse to delete a bucket that has files.
  # teardown.ps1 empties it only after a typed confirmation.
  force_destroy = var.corpus_force_destroy

  depends_on = [google_project_service.apis]
}

# The ingestion job reads the papers. Nothing else does, and nothing in the cloud writes them: you
# upload from your laptop with your own login.
resource "google_storage_bucket_iam_member" "ingest_reads_corpus" {
  bucket = google_storage_bucket.corpus.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.app["ingest"].email}"
}
