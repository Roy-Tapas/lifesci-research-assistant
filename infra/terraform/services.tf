# The four services. Only `ui` can ever be public (iam.tf, switch ui_public). Scale to zero,
# billed per request (CPU is only charged while a request is in flight), CPU boost at start-up,
# and the images pinned by digest. Nothing here holds a secret value: secrets are references to
# Secret Manager that Cloud Run resolves when an instance starts.
locals {
  # Cloud Trace for the agent (ADR 0029). Everything here is switched on and off together by
  # var.agent_tracing (default false): the collector sidecar, these variables and always-on CPU.
  # Google-Built OpenTelemetry Collector 0.166.0, pinned by digest (never by tag).
  otel_collector_image = "us-docker.pkg.dev/cloud-ops-agents-artifacts/google-cloud-opentelemetry-collector/otelcol-google@sha256:0636f9e9b777de1ac52107ee3d527ba01ac58667b609638cccaa80d7e9c916f8"

  # The same variables as compose.trace.yaml, pointed at the sidecar, and WITHOUT the three that
  # record text: OTEL_LOG_TOOL_DETAILS, OTEL_LOG_USER_PROMPTS and OTEL_LOG_TOOL_CONTENT. The agent
  # refuses all three on Cloud Run (agent_settings.py).
  agent_tracing_env = var.agent_tracing ? {
    CLAUDE_CODE_ENABLE_TELEMETRY        = "1"
    CLAUDE_CODE_ENHANCED_TELEMETRY_BETA = "1"
    OTEL_TRACES_EXPORTER                = "otlp"
    OTEL_EXPORTER_OTLP_PROTOCOL         = "http/protobuf"
    OTEL_EXPORTER_OTLP_ENDPOINT         = "http://127.0.0.1:4318"
    OTEL_TRACES_EXPORT_INTERVAL         = "1000"
    OTEL_SERVICE_NAME                   = "lifesci-agent"
  } : {}

  # Every container of a service must use the same billing mode. With request-based billing the
  # CPU stops when the answer is sent and the last spans could be lost, so the agent runs with
  # CPU always allocated while tracing is on.
  cpu_idle = { for name in ["ui", "api", "agent", "mcp"] : name => !(name == "agent" && var.agent_tracing) }

  services = {
    ui = {
      cpu         = "1"
      memory      = "1Gi"
      # One instance only (variables.tf), with session affinity (below): Gradio keeps each session's
      # queue in memory. Every open
      # page holds a heartbeat stream, and a page waiting for an answer holds a second one, so 50
      # pages need up to 100 requests at once plus assets and /ui/state: 120 leaves room.
      concurrency = 120
      max         = var.ui_max_instances
      vpc         = false
      env = {
        API_URL            = local.service_url.api
        TURNSTILE_SITE_KEY = var.turnstile_site_key
      }
      secrets = {
        VISITOR_ASSERTION_KEY = "visitor-assertion-key"
        UI_SECRET             = "ui-secret"
        TURNSTILE_SECRET      = "turnstile-secret"
      }
    }
    api = {
      cpu         = "1"
      memory      = "512Mi"
      concurrency = 20
      max         = var.api_max_instances
      vpc         = true
      env = {
        AGENT_URL            = local.service_url.agent
        MODEL_ARMOR_TEMPLATE = local.model_armor_template
      }
      secrets = {
        DATABASE_URL          = "api-database-url"
        VISITOR_ASSERTION_KEY = "visitor-assertion-key"
      }
    }
    agent = {
      cpu         = "1"
      memory      = "2Gi"
      concurrency = 1
      max         = var.agent_max_instances
      vpc         = false # no database and no private address needed; Claude is reached directly
      env = merge({
        MCP_URL      = "${local.service_url.mcp}/mcp"
        CLAUDE_MODEL = var.claude_model
      }, local.agent_tracing_env)
      secrets = {
        ANTHROPIC_API_KEY = "anthropic-api-key"
        MCP_TOKEN         = "mcp-token"
      }
    }
    mcp = {
      cpu         = "1"
      memory      = "1Gi"
      concurrency = 10
      max         = var.mcp_max_instances
      vpc         = true
      env = {
        GCP_PROJECT_ID = var.project_id
        # The MCP library only accepts its own host name unless told others.
        MCP_ALLOWED_HOSTS = trimprefix(local.service_url.mcp, "https://")
      }
      secrets = {
        MCP_DATABASE_URL = "mcp-database-url"
        MCP_TOKEN        = "mcp-token"
      }
    }
  }
}

resource "google_cloud_run_v2_service" "app" {
  for_each = local.deploy_apps ? local.services : {}

  name     = "lifesci-${each.key}"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL" # reachability is decided by IAM, see iam.tf

  # Services hold no data, so Terraform may delete them. The database is protected instead.
  deletion_protection = false

  template {
    service_account                  = google_service_account.app[each.key].email
    timeout                          = "300s"
    max_instance_request_concurrency = each.value.concurrency
    # Gradio keeps a session's queue in memory, so a question's join and its event stream must reach
    # the same instance. Cloud Run ran two ui instances at once despite max = 1 (ADR 0026), so the
    # ui turns session affinity on: a browser stays on one instance. It is best effort, so the page
    # also ends a lost wait and a reload shows the answer (ADR 0026). The other services are plain
    # request/response and do not need it.
    session_affinity = each.key == "ui"

    scaling {
      min_instance_count = 0
      max_instance_count = each.value.max
    }

    dynamic "vpc_access" {
      for_each = each.value.vpc ? [1] : []
      content {
        egress = "PRIVATE_RANGES_ONLY"
        network_interfaces {
          network    = google_compute_network.main.id
          subnetwork = google_compute_subnetwork.run.id
        }
      }
    }

    containers {
      image = var.images[each.key]

      # With a sidecar every container needs a name, and the one that receives requests needs an
      # explicit port (8080 is what Cloud Run used already). Only the traced agent gets them.
      name       = each.key == "agent" && var.agent_tracing ? "agent" : null
      depends_on = each.key == "agent" && var.agent_tracing ? ["otel-collector"] : null

      dynamic "ports" {
        for_each = each.key == "agent" && var.agent_tracing ? [1] : []
        content {
          container_port = 8080
        }
      }

      resources {
        limits            = { cpu = each.value.cpu, memory = each.value.memory }
        cpu_idle          = local.cpu_idle[each.key] # true = request-based billing
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = { for k, v in each.value.env : k => v if v != "" }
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

      startup_probe {
        http_get {
          path = "/healthz"
        }
        period_seconds    = 5
        timeout_seconds   = 3
        failure_threshold = 12
      }
    }

    # The trace collector: a second container in the agent service only. It holds no secret: its
    # configuration is a file in this repository, handed over as an environment variable and read
    # with --config=env:COLLECTOR_CONFIG. It authenticates as the agent's service account.
    dynamic "containers" {
      for_each = each.key == "agent" && var.agent_tracing ? [1] : []
      content {
        name  = "otel-collector"
        image = local.otel_collector_image
        args  = ["--config=env:COLLECTOR_CONFIG"]

        resources {
          # 0.25 CPU is above the 0.08 minimum; 256 MiB is enough for traces only.
          limits            = { cpu = "0.25", memory = "256Mi" }
          cpu_idle          = false
          startup_cpu_boost = true
        }

        env {
          name  = "COLLECTOR_CONFIG"
          value = file("${path.module}/otel/collector.yaml")
        }
        env {
          name  = "GCP_PROJECT_ID"
          value = var.project_id
        }

        startup_probe {
          http_get {
            path = "/"
            port = 13133
          }
          period_seconds    = 5
          timeout_seconds   = 3
          failure_threshold = 12
        }
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  depends_on = [
    google_secret_manager_secret_iam_member.readers,
    google_project_iam_member.api_model_armor,
    google_project_iam_member.vertex_users,
  ]
}
