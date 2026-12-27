"""Static checks on the Terraform files and deployment scripts (no Terraform, no cloud).

They hold the safety rules of the deployment in place: only the ui may be public, and only behind
a switch that is off; no secret value can reach a file or the state; the database is protected;
scripts never delete Docker volumes or put a secret on a command line.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TF = ROOT / "infra" / "terraform"
SCRIPTS = ROOT / "scripts" / "deploy"


def tf(name: str) -> str:
    return (TF / name).read_text(encoding="utf-8")


def all_tf() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(TF.glob("*.tf")))


def block(text: str, start: str) -> str:
    """The text from `start` to the matching closing brace of the block that opens on its line."""
    at = text.index(start)
    depth, i = 0, text.index("{", at)
    for j in range(i, len(text)):
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[at : j + 1]
    raise AssertionError(start)


def test_only_one_public_binding_and_it_is_the_ui_behind_the_switch() -> None:
    assert all_tf().count("allUsers") == 1
    assert "allAuthenticatedUsers" not in all_tf()
    public = block(
        tf("iam.tf"), 'resource "google_cloud_run_v2_service_iam_member" "ui_public"'
    )
    assert "var.ui_public" in public and '["ui"]' in public and "allUsers" in public


def test_the_public_switch_is_off_by_default() -> None:
    switch = block(tf("variables.tf"), 'variable "ui_public"')
    assert re.search(r"default\s*=\s*false", switch)
    example = (TF / "terraform.tfvars.example").read_text(encoding="utf-8")
    assert re.search(r"ui_public\s*=\s*false", example)


def test_ui_runs_one_instance_with_room_for_fifty_open_pages() -> None:
    """Gradio keeps each session's queue in memory, so a second instance would split a session's
    join from its event stream (ADR 0024). Cloud Run did run two at once despite max = 1 (ADR 0026),
    so session affinity is on for the ui. Each open page holds a heartbeat stream and a waiting one
    a second, so 50 pages need about 100 concurrent requests."""
    v = tf("variables.tf")
    assert re.search(r'variable "ui_max_instances".*?default\s*=\s*1\b', v, re.DOTALL)
    assert "var.ui_max_instances == 1" in v
    ui = tf("services.tf").split("    api = {")[0]
    assert "max         = var.ui_max_instances" in ui
    concurrency = int(re.search(r"concurrency = (\d+)", ui).group(1))  # type: ignore[union-attr]
    assert 100 <= concurrency <= 1000  # 1000 is Cloud Run's own ceiling
    assert 'session_affinity = each.key == "ui"' in tf("services.tf")


def test_session_affinity_is_on_for_the_ui_only() -> None:
    """The incident of 26 December 2026: two ui instances were alive at once and a question's join
    and event stream reached different ones. Affinity keeps a browser on one instance."""
    services = tf("services.tf")
    assert services.count("session_affinity =") == 1  # one setting, in the shared template
    setting = re.search(r"^\s*session_affinity\s*=\s*(.+)$", services, re.MULTILINE)
    assert setting is not None and setting.group(1).strip() == 'each.key == "ui"'


def test_nothing_else_sets_ui_max_instances() -> None:
    """A variable file, an override, a script or a command line must not raise it again."""
    found = []
    for path in [
        *TF.glob("*"),
        *(ROOT / "scripts").rglob("*"),
        *(ROOT / "deploy").rglob("*"),
    ]:
        if not path.is_file() or path.suffix in {".pyc", ".tfstate", ".backup"}:
            continue
        if (
            path.name.startswith("terraform.tfstate")
            or path.name == "test_cloud_files.py"
        ):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "ui_max_instances" in text:
            found.append(path.name)
    assert sorted(found) == ["services.tf", "variables.tf"]


def test_instance_limits() -> None:
    v = tf("variables.tf")
    assert re.search(r'variable "api_max_instances".*?default\s*=\s*1\b', v, re.DOTALL)
    assert "var.api_max_instances == 1" in v
    assert re.search(
        r'variable "agent_max_instances".*?default\s*=\s*3\b', v, re.DOTALL
    )
    assert "var.agent_max_instances <= 3" in v
    s = tf("services.tf")
    assert "min_instance_count = 0" in s
    assert 'timeout                          = "300s"' in s
    assert "startup_cpu_boost = true" in s and 'path = "/healthz"' in s


def test_no_secret_value_can_enter_terraform() -> None:
    text = all_tf()
    assert "google_secret_manager_secret_version" not in text
    assert "secret_data" not in text
    # The only password Terraform may touch is ephemeral and write-only: never in state or plan.
    assert not re.search(r"^\s*resource\s+\"random_password\"", text, re.MULTILINE)
    assert not re.search(r"^\s*password\s*=", text, re.MULTILINE)
    db = tf("database.tf")
    assert 'ephemeral "random_password"' in db
    assert "password_wo         = ephemeral.random_password." in db
    # The version never changes: a bump would reset the password behind database-url's back.
    assert re.search(r"password_wo_version\s*=\s*1\b", db)
    assert "secret_key_ref" in tf("services.tf") and 'version = "latest"' in tf(
        "services.tf"
    )
    for var in ("ANTHROPIC_API_KEY", "TURNSTILE_SECRET", "DATABASE_URL", "MCP_TOKEN"):
        # always a Secret Manager reference, never a plain env value
        assert not re.search(
            rf'{var}\s*=\s*"(?!(anthropic|turnstile|database|api-database|mcp)-)',
            tf("services.tf"),
        )


def test_no_local_only_switch_reaches_the_cloud() -> None:
    text = all_tf() + "\n".join(
        p.read_text(encoding="utf-8") for p in SCRIPTS.glob("*.ps1")
    )
    for name in (
        "LIFESCI_ALLOW_FAKES",
        "MODEL_ARMOR_BASE_URL",
        "API_LOCAL_IDENTITY",
        "UI_LOCAL_MODE",
        "API_ADMIN_TOKEN",
        "GCE_METADATA_HOST",
    ):
        assert name not in text, name


def test_the_database_is_private_protected_and_backed_up() -> None:
    d = tf("database.tf")
    assert 'database_version = "POSTGRES_17"' in d
    assert 'edition                     = "ENTERPRISE"' in d
    assert 'availability_type           = "ZONAL"' in d
    assert "ipv4_enabled    = false" in d
    assert "cloudsql.enable_pg_textsearch" in d
    assert "point_in_time_recovery_enabled = true" in d
    assert "retained_backups = 7" in d
    assert d.count("var.db_deletion_protection") == 2
    assert re.search(
        r'variable "db_deletion_protection".*?default\s*=\s*true',
        tf("variables.tf"),
        re.DOTALL,
    )
    assert "disk_autoresize_limit" in d


def test_each_service_reads_only_its_own_secrets() -> None:
    iam, services = tf("iam.tf"), tf("services.tf")
    readers = block(iam, "secret_readers = {")
    allowed = {
        (m["account"], m["secret"])
        for m in re.finditer(
            r'secret\s*=\s*"([a-z-]+)",\s*account\s*=\s*"([a-z]+)"', readers
        )
        for m in [{"secret": m.group(1), "account": m.group(2)}]
    }
    for svc in ("ui", "api", "agent", "mcp"):
        body = block(services, f"    {svc} = {{")
        secrets_block = block(body, "secrets = {")
        for ref in re.findall(r'=\s*"([a-z-]+)"', secrets_block):
            assert (svc, ref) in allowed, f"{svc} reads {ref} without a grant"
    # the mcp service must not read the owner database URL, and the agent no database at all
    assert ("mcp", "database-url") not in allowed
    assert not [a for a in allowed if a[0] == "agent" and "database" in a[1]]


def test_one_service_account_per_service_and_no_keys_or_broad_roles() -> None:
    text = all_tf()
    assert "google_service_account_key" not in text
    for broad in (
        "roles/owner",
        "roles/editor",
        "roles/run.admin",
        "roles/iam.serviceAccountUser",
        "roles/secretmanager.admin",
        "roles/cloudsql.admin",
    ):
        assert broad not in text, broad
    for name in ("ui", "api", "agent", "mcp", "migrate", "ingest", "ops", "scheduler"):
        assert re.search(
            rf'^\s*{name}\s*=\s*"', block(tf("iam.tf"), "accounts = {"), re.MULTILINE
        )
    s = tf("services.tf")
    assert (
        "service_account                  = google_service_account.app[each.key].email"
        in s
    )
    assert "google_project_iam_member.api_model_armor" in s


def test_invoker_chain_is_exactly_ui_api_agent_mcp() -> None:
    chain = block(tf("iam.tf"), "invokers")
    pairs = re.findall(r'service = "(\w+)", account = "(\w+)"', chain)
    assert pairs == [("api", "ui"), ("agent", "api"), ("mcp", "agent")]


def test_images_are_pinned_by_digest_and_the_network_has_no_nat() -> None:
    assert "@sha256:" in tf("variables.tf")
    assert "google_compute_router_nat" not in all_tf()
    assert 'egress = "PRIVATE_RANGES_ONLY"' in tf("services.tf")
    # the agent needs no private network at all
    agent = block(tf("services.tf"), "    agent = {")
    assert "vpc         = false" in agent


def test_maintenance_runs_as_jobs_without_an_admin_token() -> None:
    assert "oauth_token" in tf("scheduler.tf") and "oidc_token" not in tf(
        "scheduler.tf"
    )
    assert "api.admin" in tf("jobs.tf")


def test_provider_lock_file_is_committed_and_state_is_ignored() -> None:
    assert (TF / ".terraform.lock.hcl").exists()
    ignored = subprocess.run(
        [
            "git",
            "check-ignore",
            "infra/terraform/terraform.tfstate",
            "infra/terraform/terraform.tfvars",
            "backups/x.dump",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    assert len(ignored) == 3


def test_no_backup_state_or_variable_file_is_tracked_by_git() -> None:
    files = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\n")
    bad = [
        f
        for f in files
        if re.search(
            r"\.(dump|pgdump|backup|bak|tfstate|tfplan)(\.|$)|\.sql\.(gz|bz2)$|^backups/",
            f,
        )
        or f.endswith((".tfvars", ".auto.tfvars.json"))
    ]
    assert bad == []


def test_scripts_are_ascii_and_never_delete_volumes_or_expose_secrets() -> None:
    for path in SCRIPTS.glob("*.ps1"):
        text = path.read_text(encoding="utf-8")
        assert text.isascii(), path.name
        for forbidden in (
            "down -v",
            "--volumes",
            "volume rm",
            "volume prune",
            "system prune",
            "-Force -Recurse",
        ):
            assert forbidden not in text, (path.name, forbidden)
        assert not re.search(
            r"--password|-Password\b|--data=|secrets versions add", text, re.IGNORECASE
        ), path.name
        assert not re.search(
            r"Write-Host[^\n]*\$(password|v|value)\b", text, re.IGNORECASE
        ), path.name


def test_dangerous_scripts_need_a_typed_confirmation() -> None:
    expected = {
        "02-foundations.ps1": "'CREATE'",
        "05-deploy.ps1": "'DEPLOY'",
        "go-public.ps1": "'GO PUBLIC'",
        "rollback.ps1": "'ROLLBACK'",
        "teardown.ps1": '"DELETE $script:Project"',
        "run-job.ps1": "'INGEST'",
    }
    for name, phrase in expected.items():
        assert f"Confirm-Typed {phrase}" in (SCRIPTS / name).read_text(
            encoding="utf-8"
        ), name
    td = (SCRIPTS / "teardown.ps1").read_text(encoding="utf-8")
    assert td.index("Confirm-Typed") < td.index("destroy")


def test_the_check_script_creates_nothing() -> None:
    text = (SCRIPTS / "01-check.ps1").read_text(encoding="utf-8")
    assert not re.search(r"'(apply|destroy|create|enable|deploy|push)'", text)
    assert "terraform" in text.lower() and "'validate'" in text


def test_the_cloud_check_runs_in_cloud_mode_and_never_deletes_volumes() -> None:
    folder = ROOT / "deploy" / "cloud-check"
    compose = (folder / "compose.yaml").read_text(encoding="utf-8")
    run = (folder / "run.ps1").read_text(encoding="utf-8")
    assert "K_SERVICE: cloudcheck" in compose
    for local_only in ("API_LOCAL_IDENTITY", "UI_LOCAL_MODE"):
        assert local_only not in compose
    assert "tmpfs" in compose and "volumes:\n  pgdata" not in compose
    assert run.isascii()
    for forbidden in ("down -v", "--volumes", "volume rm", "prune"):
        assert forbidden not in run
    # the fakes never listen on the ports of the normal local stack
    for port in ("8000:", "7860:", "5432:"):
        assert f'"127.0.0.1:{port}' not in compose


def test_only_the_migration_job_can_read_the_owner_login() -> None:
    iam = tf("iam.tf")
    owners = re.findall(r'secret\s*=\s*"database-url",\s*account\s*=\s*"(\w+)"', iam)
    assert owners == ["migrate"]
    # the api, the operator job and ingestion each get a limited role's URL
    assert 'secret = "api-database-url", account = "api"' in iam
    assert 'secret = "api-database-url", account = "ops"' in iam
    assert 'secret = "ingest-database-url", account = "ingest"' in iam
    jobs, services = tf("jobs.tf"), tf("services.tf")
    assert services.count('"database-url"') == 0
    assert jobs.count('DATABASE_URL = "database-url"') == 1  # the migration job
    assert 'DATABASE_URL = "ingest-database-url"' in jobs
    assert 'secrets["api-database-url"]' not in jobs  # via app["..."], checked next
    assert 'app["api-database-url"]' in jobs and 'app["database-url"]' not in jobs
    # the migration job creates all three limited roles and stores their URLs
    assert "lifesci_api:api-database-url" in jobs
    assert "lifesci_ingest:ingest-database-url" in jobs
    assert "lifesci_mcp:mcp-database-url" in jobs


def test_embedding_calls_use_a_custom_role_not_aiplatform_user() -> None:
    iam = tf("iam.tf")
    assert "roles/aiplatform" not in all_tf()
    role = block(iam, 'resource "google_project_iam_custom_role" "embedding_caller"')
    assert "var.embedding_permissions" in role
    default = block(tf("variables.tf"), 'variable "embedding_permissions"')
    assert 'default     = ["aiplatform.endpoints.predict"]' in default
    for broad in ("admin", "setPublisherModelConfig", "deploy", "delete", "*"):
        assert broad not in default.split("default")[1]
    members = block(iam, 'resource "google_project_iam_member" "vertex_users"')
    assert 'toset(["mcp", "ingest"])' in members and "embedding_caller.id" in members


def test_the_corpus_bucket_is_private_and_only_ingestion_reads_it() -> None:
    storage = tf("storage.tf")
    bucket = block(storage, 'resource "google_storage_bucket" "corpus"')
    assert 'public_access_prevention    = "enforced"' in bucket
    assert "uniform_bucket_level_access = true" in bucket
    assert "enabled = true" in bucket  # versioning
    assert "force_destroy = var.corpus_force_destroy" in bucket
    assert "default     = false" in block(
        tf("variables.tf"), 'variable "corpus_force_destroy"'
    )
    grants = re.findall(r"resource \"google_storage_bucket_iam_\w+\"", all_tf())
    assert len(grants) == 1
    assert "roles/storage.objectViewer" in storage and 'app["ingest"]' in storage
    assert "allUsers" not in storage and "objectAdmin" not in storage


def test_cloud_ingestion_uses_the_staged_papers_and_never_downloads() -> None:
    jobs = tf("jobs.tf")
    ingest = block(jobs, "ingest = {")
    assert "ingestion.stage pull" in ingest and "--expect ${var.corpus_files}" in ingest
    assert "ingestion.fetch" not in jobs
    # The job's database role has no DDL (migration 009): the pipeline must not run migrations.
    assert "python -m ingestion.pipeline --no-migrate" in ingest
    assert "ingestion.stage" in (
        ROOT / "ingestion" / "src" / "ingestion" / "stage.py"
    ).read_text(encoding="utf-8").replace(
        "python -m ingestion.stage", "ingestion.stage"
    )


def test_papers_are_never_in_git_or_images() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "data"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert tracked == ["data/raw/checksums.json"]
    assert "data/raw" in (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "data/raw/*" in (ROOT / ".gitignore").read_text(encoding="utf-8")


def test_tfvars_and_state_are_ignored_and_the_example_has_no_personal_values() -> None:
    for name in ("terraform.tfvars", "terraform.tfstate", "terraform.tfstate.backup"):
        done = subprocess.run(
            ["git", "check-ignore", "-q", f"infra/terraform/{name}"],
            cwd=ROOT,
            check=False,
        )
        assert done.returncode == 0, name
    example = tf("terraform.tfvars.example")
    assert "you@example.com" in example and "018B3C" not in example
    assert 'turnstile_site_key = ""' in example


def test_the_turnstile_placeholder_is_refused_by_terraform_and_the_check() -> None:
    variable = block(tf("variables.tf"), 'variable "turnstile_site_key"')
    assert "validation {" in variable and "regex" in variable
    assert not re.search(r"REPLACE_ME", "0x4AAAAAAAexample_site_key")
    check = (SCRIPTS / "01-check.ps1").read_text(encoding="utf-8")
    common = (SCRIPTS / "common.ps1").read_text(encoding="utf-8")
    assert "REPLACE_ME" in check and "Test-GitIgnored" in check
    assert "check-ignore" in common and "Get-ExitCode" in common


def test_corpus_scripts_exist_and_teardown_empties_the_bucket() -> None:
    upload = (SCRIPTS / "07-upload-corpus.ps1").read_text(encoding="utf-8")
    assert "ingestion.stage" in upload and "--expect" in upload
    compare = (SCRIPTS / "08-compare-corpus.ps1").read_text(encoding="utf-8")
    assert "fingerprint" in compare and "--remote" in compare
    teardown = (SCRIPTS / "teardown.ps1").read_text(encoding="utf-8")
    assert "corpus_force_destroy=true" in teardown
    for script in (upload, compare):
        assert script.isascii()


def test_the_cloud_check_runs_the_api_as_its_limited_role() -> None:
    compose = (ROOT / "deploy" / "cloud-check" / "compose.yaml").read_text(
        encoding="utf-8"
    )
    api = compose.split("  api:\n")[1].split("  api-no-armor:")[0]
    assert "DATABASE_URL: postgresql://lifesci_api:" in api
    assert "DATABASE_URL: postgresql://lifesci:" not in api
    run = (ROOT / "deploy" / "cloud-check" / "run.ps1").read_text(encoding="utf-8")
    assert "check_roles.py" in run and "lifesci_ingest PASSWORD" in run
    checker = (ROOT / "deploy" / "cloud-check" / "check_roles.py").read_text(
        encoding="utf-8"
    )
    assert "InsufficientPrivilege" in checker and "TRUNCATE" in checker


def test_postgres_user_gets_a_write_only_password_at_creation() -> None:
    # The Cloud SQL API answers "Missing user password" for a PostgreSQL user without one.
    v = tf("versions.tf")
    assert 'required_version = ">= 1.11.0"' in v  # write-only arguments need 1.11
    assert "hashicorp/random" in v
    user = re.search(
        r'resource "google_sql_user" "app" \{.*?\n\}', tf("database.tf"), re.DOTALL
    )
    assert user and "password_wo " in user.group(0)


def test_foundations_enables_the_bootstrap_apis_after_a_confirmation_and_before_the_plan() -> (
    None
):
    text = (SCRIPTS / "02-foundations.ps1").read_text(encoding="utf-8")
    enable = text.index("'services', 'enable'")
    assert text.index("cloudresourcemanager.googleapis.com") < enable
    assert "serviceusage.googleapis.com" in text
    assert text.index("Confirm-Typed 'ENABLE'") < enable < text.index("'plan'")
    assert "serviceusage.googleapis.com" in tf("apis.tf")


def test_startup_probe_is_liveness_only_and_the_agent_checks_mcp_on_readyz() -> None:
    """The first deployment failed because the agent's /healthz called MCP before the invoker
    binding existed. Every startup probe must hit a route that calls nothing else."""
    s = tf("services.tf")
    assert 'path = "/healthz"' in s and "/readyz" not in s
    agent = (ROOT / "services/agent/src/lifesci_agent/server.py").read_text(
        encoding="utf-8"
    )
    health = agent[agent.index('"/healthz"') : agent.index('"/readyz"')]
    assert "list_tools" not in health and "load_agent_settings" not in health
    assert '"/readyz"' in agent
    smoke = (ROOT / "scripts/deploy/06-smoke-test.ps1").read_text(encoding="utf-8")
    assert "'agent', '/ready'" in smoke


def code_only(path: Path) -> str:
    """A script without its comment lines."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(x for x in lines if not x.lstrip().startswith("#"))


def test_nothing_calls_a_z_path_through_a_run_app_address() -> None:
    """Cloud Run answers /healthz itself with a 404 and never forwards it (ADR 0023). Scripts
    that call a service by its run.app address must use /health and /ready, and the smoke test
    must not take a 404 as a pass."""
    import re

    for name in ("06-smoke-test.ps1", "go-public.ps1", "pause-demo.ps1"):
        text = code_only(ROOT / "scripts/deploy" / name)
        assert not re.search(r"/(healthz|readyz)\b", text), name
    smoke = code_only(ROOT / "scripts/deploy/06-smoke-test.ps1")
    assert (
        '/health"' in smoke
        and "'ui', '/health'" in smoke
        and "'mcp', '/health'" in smoke
    )
    assert "404" not in smoke
    assert "-eq 403 -or $code -eq 401" in smoke
    # the startup probe is internal (it reaches the container directly), so it may keep /healthz
    assert 'path = "/healthz"' in tf("services.tf")
    runbook = (ROOT / "docs/deploy-runbook.md").read_text(encoding="utf-8")
    assert "`agent/ready`" in runbook
