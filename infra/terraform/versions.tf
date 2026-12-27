terraform {
  required_version = ">= 1.11.0" # write-only arguments (password_wo) need 1.11

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    # Only for ephemeral.random_password: the value is never stored in state or in a plan.
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # State stays on this computer (infra/terraform/terraform.tfstate, ignored by Git). It holds
  # resource names and addresses but no secret value: secrets are created empty (secrets.tf)
  # and the database password only ever exists as an ephemeral/write-only value (database.tf). Back the file up; see the runbook.
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Billing budgets are charged to this project's quota, not to the caller's.
  user_project_override = true
  billing_project       = var.project_id
}
