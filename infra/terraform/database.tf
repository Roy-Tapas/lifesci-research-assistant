resource "google_sql_database_instance" "main" {
  name             = "lifesci-pg"
  region           = var.region
  database_version = "POSTGRES_17"

  deletion_protection = var.db_deletion_protection

  settings {
    tier                        = var.db_tier
    edition                     = "ENTERPRISE"
    availability_type           = "ZONAL"
    deletion_protection_enabled = var.db_deletion_protection

    disk_type             = "PD_SSD"
    disk_size             = var.db_disk_gb
    disk_autoresize       = true
    disk_autoresize_limit = var.db_disk_limit_gb

    ip_configuration {
      ipv4_enabled    = false # no public address at all
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }

    backup_configuration {
      enabled                        = true
      start_time                     = "03:00"
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7

      backup_retention_settings {
        retained_backups = 7
        retention_unit   = "COUNT"
      }
    }

    # Needs a restart to change, so it is set here at creation. Then CREATE EXTENSION
    # pg_textsearch runs in migration 002.
    database_flags {
      name  = "cloudsql.enable_pg_textsearch"
      value = "on"
    }

    maintenance_window {
      day          = 7 # Sunday
      hour         = 4
      update_track = "stable"
    }

    user_labels = {
      app = "lifesci"
    }
  }

  depends_on = [google_service_networking_connection.private_services]
}

resource "google_sql_database" "app" {
  name     = "lifesci"
  instance = google_sql_database_instance.main.name
}

# The Cloud SQL API refuses to create a PostgreSQL user without a password ("Error 400: Missing user
# password"; the provider docs say password is required for Postgres). So the user is created with a
# throwaway password that is ephemeral (never in state, plan, logs or Git) and write-only
# (password_wo). Nobody ever sees it. scripts/deploy/03-add-secrets.ps1 then sets the real password
# through the Cloud SQL API and stores the URL in the database-url secret, in the same run.
#
# password_wo_version MUST stay 1. A write-only value is sent to Google only when this number
# changes. A new ephemeral value is generated on every plan, so changing the number would reset the
# password behind the database-url secret's back. To rotate: rerun 03-add-secrets.ps1 -Replace database-url.
ephemeral "random_password" "app_user_initial" {
  length  = 32
  special = false
}

resource "google_sql_user" "app" {
  name                = "lifesci"
  instance            = google_sql_database_instance.main.name
  deletion_policy     = "ABANDON"
  password_wo         = ephemeral.random_password.app_user_initial.result
  password_wo_version = 1
}
