# Jobs run on demand or on a schedule, inside the VPC. None is public and none has a secret value
# in its definition.
locals {
  jobs = {
    # Schema, extensions, the three limited roles and their passwords (stored straight into Secret
    # Manager). The only place the owner URL is used.
    migrate = {
      image   = "ingestion"
      account = "migrate"
      cpu     = "1"
      memory  = "1Gi"
      timeout = "900s"
      command = ["sh", "-c"]
      args    = ["python -m retrieval.migrate && python -m retrieval.provision --secret-manager \"$GCP_PROJECT_ID\" lifesci_mcp:mcp-database-url lifesci_api:api-database-url lifesci_ingest:ingest-database-url"]
      env     = { GCP_PROJECT_ID = var.project_id }
      secrets = { DATABASE_URL = "database-url" }
    }
    # --no-migrate: this job's database role has no DDL by design (migration 009), so it must not
    # run migrations; the migrate job owns the schema.
    # Copy the papers you ingested locally from the private corpus bucket (every file checked
    # against checksums.json, no download from the internet), then chunk and embed them with
    # Vertex AI. The ingest role can write knowledge and nothing else.
    ingest = {
      image   = "ingestion"
      account = "ingest"
      cpu     = "2"
      memory  = "4Gi"
      timeout = "3600s"
      command = ["sh", "-c"]
      args    = ["python -m ingestion.stage pull gs://${google_storage_bucket.corpus.name}/${var.corpus_prefix} data/raw --expect ${var.corpus_files} && python -m ingestion.pipeline --no-migrate"]
      env     = { GCP_PROJECT_ID = var.project_id }
      secrets = { DATABASE_URL = "ingest-database-url" }
    }
    # Operator commands: scripts run `python -m api.admin --remote ...`, which starts this job with
    # their arguments. The default arguments only print a report.
    admin = {
      image   = "api"
      account = "ops"
      cpu     = "1"
      memory  = "512Mi"
      timeout = "300s"
      command = ["python", "-m", "api.admin"]
      args    = ["link", "report"]
      env     = {}
      secrets = { DATABASE_URL = "api-database-url" }
    }
  }

  maintenance = {
    sweep     = { schedule = "*/5 * * * *", description = "Fail and settle abandoned runs" }
    retention = { schedule = "30 3 * * *", description = "Delete expired anonymous sessions and old network hashes" }
  }
}

resource "google_cloud_run_v2_job" "ops" {
  # migrate exists from stage 1; ingest and admin need secrets that migrate writes (stage 2)
  for_each = { for name, job in local.jobs : name => job if local.deploy_apps || (local.deploy_migrate && name == "migrate") }

  name                = "lifesci-${each.key}"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = google_service_account.app[each.value.account].email
      max_retries     = 0
      timeout         = each.value.timeout

      vpc_access {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network    = google_compute_network.main.id
          subnetwork = google_compute_subnetwork.run.id
        }
      }

      containers {
        image   = var.images[each.value.image]
        command = each.value.command
        args    = each.value.args

        resources {
          limits = { cpu = each.value.cpu, memory = each.value.memory }
        }

        dynamic "env" {
          for_each = each.value.env
          content {
            name  = env.key
            value = env.value
          }
        }

        dynamic "env" {
          for_each = each.value.secrets
          content {
            name = env.key
            value_source {
              secret_key_ref {
                secret  = google_secret_manager_secret.app[env.value].secret_id
                version = "latest"
              }
            }
          }
        }
      }
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.readers]
}

resource "google_cloud_run_v2_job" "maintenance" {
  for_each = local.deploy_apps ? local.maintenance : {}

  name                = "lifesci-${each.key}"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = google_service_account.app["ops"].email
      max_retries     = 0
      timeout         = "300s"

      vpc_access {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network    = google_compute_network.main.id
          subnetwork = google_compute_subnetwork.run.id
        }
      }

      containers {
        image   = var.images["api"]
        command = ["python", "-m", "api.admin"]
        args    = [each.key]

        resources {
          limits = { cpu = "1", memory = "512Mi" }
        }

        env {
          name = "DATABASE_URL"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.app["api-database-url"].secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.readers]
}
