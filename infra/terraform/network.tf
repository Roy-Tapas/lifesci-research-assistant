resource "google_compute_network" "main" {
  name                    = "lifesci"
  auto_create_subnetworks = false

  depends_on = [google_project_service.apis]
}

# Cloud Run (api, mcp and the jobs) leaves through this subnet with Direct VPC egress, to reach
# Cloud SQL's private address. Only private ranges go through it; traffic to the internet and
# to Google APIs leaves directly, so no Cloud NAT is needed (and none is created).
resource "google_compute_subnetwork" "run" {
  name                     = "lifesci-run"
  region                   = var.region
  network                  = google_compute_network.main.id
  ip_cidr_range            = "10.10.0.0/24"
  private_ip_google_access = true
}

# Private services access: the address block that Cloud SQL's private IP is taken from.
resource "google_compute_global_address" "private_services" {
  name          = "lifesci-private-services"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 24
  network       = google_compute_network.main.id
}

resource "google_service_networking_connection" "private_services" {
  network                 = google_compute_network.main.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.private_services.name]
  deletion_policy         = "ABANDON"

  depends_on = [google_project_service.apis]
}
