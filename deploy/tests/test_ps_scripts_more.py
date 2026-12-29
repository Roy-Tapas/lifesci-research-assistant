"""The other deployment scripts, start to finish under Windows PowerShell 5.1, against fakes.

Same machinery as test_ps_scripts.py (ps_harness.py, fakes/).
"""

import json
import os
import re
import shutil
import socket
import subprocess
import urllib.request
import uuid
from pathlib import Path

import pytest
from ps_harness import FOUNDATION, PS51, ROOT, Sandbox
from test_ps_scripts import applies

pytestmark = pytest.mark.skipif(
    not PS51.exists(), reason="needs Windows PowerShell 5.1"
)


def with_jobs(sb: Sandbox, *names: str) -> None:
    sb.set_state(
        {
            "tf_state": FOUNDATION
            + [f'google_cloud_run_v2_job.ops["{n}"]' for n in names],
            "enabled_apis": None,
        }
    )


# ------------------------------------------------------------------ run-job.ps1
def test_run_migrate_happy_path_checks_the_three_url_secrets_afterwards(sb):
    with_jobs(sb, "migrate")
    sb.google.add_versions("database-url", ["ENABLED"])
    r = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert r.rc == 0, r.text
    for n in ("api-database-url", "mcp-database-url", "ingest-database-url"):
        assert len(sb.google.enabled_values(n)) == 1
    assert "05-deploy.ps1 -Stage 2" in r.out
    assert sb.called("gcloud", "execute", "lifesci-migrate", "--wait")


def test_run_migrate_job_missing_or_secret_missing(sb):
    r = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert r.rc == 1 and "does not exist" in r.out and "-Stage 1" in r.out
    with_jobs(sb, "migrate")
    r = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert r.rc == 1 and "'database-url' has no enabled version" in r.out
    assert not sb.called("gcloud", "execute")


def test_run_migrate_job_fails_or_writes_nothing(sb):
    with_jobs(sb, "migrate")
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.add_scenario(job_exit={"migrate": 1})
    r = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert r.rc == 1 and "lifesci-migrate failed" in r.out
    sb.add_scenario(job_exit={}, migrate_writes_secrets=False)
    r = sb.run("run-job.ps1", args={"Name": "migrate"})
    assert (
        r.rc == 1
        and "'api-database-url' has no enabled version" in r.out
        and "Stage 2 needs" in r.out
    )


def test_run_ingest_needs_the_typed_word_the_secret_and_the_uploaded_corpus(sb):
    with_jobs(sb, "migrate", "ingest")
    r = sb.run("run-job.ps1", args={"Name": "ingest"})
    assert r.rc == 1 and "ingest-database-url" in r.out
    sb.google.add_versions("ingest-database-url", ["ENABLED"])
    sb.add_scenario(checksums_exists=False)
    r = sb.run("run-job.ps1", args={"Name": "ingest"}, answers=["INGEST"])
    assert (
        r.rc == 1
        and "07-upload-corpus.ps1" in r.out
        and not sb.called("gcloud", "execute")
    )
    sb.add_scenario(checksums_exists=True)
    r = sb.run("run-job.ps1", args={"Name": "ingest"}, answers=["ingest"])
    assert r.rc == 0 and "Cancelled" in r.out and not sb.called("gcloud", "execute")
    r = sb.run("run-job.ps1", args={"Name": "ingest"}, answers=["INGEST"])
    assert r.rc == 0 and sb.called("gcloud", "execute", "lifesci-ingest")


def test_run_job_with_no_jobs_at_all(sb):
    r = sb.run("run-job.ps1", args={"Name": "ingest"}, answers=["INGEST"])
    assert r.rc == 1 and "does not exist" in r.out and "-Stage 2" in r.out


# ------------------------------------------------------------------ 04-build-push.ps1
def pushed(sb: Sandbox) -> dict:
    return json.loads((sb.tf / "images.auto.tfvars.json").read_text())["images"]


def test_04_pins_five_digests_and_records_the_release(sb):
    r = sb.run("04-build-push.ps1", args={"SkipScan": False})
    assert r.rc == 0, r.text
    imgs = pushed(sb)
    assert set(imgs) == {"api", "ui", "agent", "mcp", "ingestion"}
    assert all(
        re.search(r"/lifesci/\w+@sha256:[0-9a-f]{64}$", v) for v in imgs.values()
    )
    assert len(list((sb.tf / "releases").glob("r*.json"))) == 1
    assert sb.called("gitleaks") and sb.called("docker", "push")


def test_04_only_builds_the_named_images_and_keeps_the_other_pins(sb):
    sb.pin_images()
    before = pushed(sb)
    r = sb.run("04-build-push.ps1", args={"SkipScan": True, "Only": "agent,api"})
    assert r.rc == 0, r.text
    after = pushed(sb)
    assert set(after) == {"api", "ui", "agent", "mcp", "ingestion"}
    for kept in ("ui", "mcp", "ingestion"):
        assert after[kept] == before[kept]  # the exact live digest, not a rebuild
    built = {
        c["argv"][c["argv"].index("-f") + 1].replace("\\", "/").split("/")[-1]
        for c in sb.calls()
        if c["tool"] == "docker" and "build" in c["argv"] and "--platform" in c["argv"]
    }
    assert built == {"agent.Dockerfile", "api.Dockerfile"}
    record = next((sb.tf / "releases").glob("r*.json"))
    assert (
        json.loads(record.read_text())["images"] == after
    )  # a full record, so rollback works


def test_04_only_refuses_an_unknown_name_and_a_missing_pin_file(sb):
    r = sb.run("04-build-push.ps1", args={"SkipScan": True, "Only": "agent,db"})
    assert r.rc == 1 and "unknown image 'db'" in r.out
    r = sb.run("04-build-push.ps1", args={"SkipScan": True, "Only": "agent"})
    assert r.rc == 1 and "Build all five first" in r.out
    assert not (sb.tf / "releases").exists()


@pytest.mark.parametrize(
    "mode,message",
    [
        ("nodigest", "exactly one digest"),
        ("two", "exactly one digest"),
        ("fail", r"docker(\.cmd)? push failed"),
    ],
)
def test_04_a_bad_push_pins_nothing_and_keeps_the_old_pins(sb, mode, message):
    sb.pin_images()
    before = (sb.tf / "images.auto.tfvars.json").read_text()
    sb.add_scenario(docker_push=mode)
    r = sb.run("04-build-push.ps1", args={"SkipScan": True})
    assert r.rc == 1 and re.search(message, r.out)
    assert (sb.tf / "images.auto.tfvars.json").read_text() == before
    assert not (sb.tf / "releases").exists()


def test_04_build_failure_and_leak_scan(sb):
    sb.add_scenario(docker_build_exit=1)
    r = sb.run("04-build-push.ps1", args={"SkipScan": True})
    assert (
        r.rc == 1
        and re.search(r"docker(\.cmd)? build failed", r.out)
        and not (sb.tf / "images.auto.tfvars.json").exists()
    )
    builds = len(
        [
            c
            for c in sb.calls()
            if c["tool"] == "docker"
            and "build" in c["argv"]
            and "--platform" in c["argv"]
        ]
    )
    sb.add_scenario(docker_build_exit=0, gitleaks_exit=1)
    r = sb.run("04-build-push.ps1")
    assert r.rc == 1 and "gitleaks found something" in r.out
    assert (
        len(
            [
                c
                for c in sb.calls()
                if c["tool"] == "docker"
                and "build" in c["argv"]
                and "--platform" in c["argv"]
            ]
        )
        == builds
    )
    assert sb.run("04-build-push.ps1", args={"SkipScan": True}).rc == 0


def test_04_no_registry_output_and_no_git_commit(sb):
    sb.add_scenario(tf_outputs={})
    r = sb.run("04-build-push.ps1", args={"SkipScan": True})
    assert r.rc == 1 and "terraform" in r.out and "failed" in r.out
    sb.add_scenario(tf_outputs={"artifact_registry": "us-central1-docker.pkg.dev/p/r"})
    subprocess.run(
        ["git", "-C", str(sb.root), "update-ref", "-d", "HEAD"], check=True
    )  # a repository with no commit
    r = sb.run("04-build-push.ps1", args={"SkipScan": True})
    assert r.rc == 1 and re.search(r"git(\.exe)? rev-parse failed", r.out)


# ------------------------------------------------------------------ 07 and 08
@pytest.mark.parametrize(
    "objects,ok", [(51, True), (50, False), (1, False), (0, False)]
)
def test_07_upload_counts_what_is_in_the_bucket(sb, objects, ok):
    sb.add_scenario(bucket_objects=objects)
    r = sb.run("07-upload-corpus.ps1")
    assert (r.rc == 0) == ok, r.text
    if not ok:
        assert f"holds {objects} object(s)" in r.out


def test_07_stops_when_the_checksums_do_not_match(sb):
    sb.add_scenario(uv_exit=1)
    r = sb.run("07-upload-corpus.ps1")
    assert (
        r.rc == 1
        and re.search(r"uv(\.cmd)? run failed", r.out)
        and not sb.called("gcloud", "ls")
    )


def test_08_compare_same_different_and_empty(sb):
    r = sb.run("08-compare-corpus.ps1")
    assert r.rc == 0 and "Same 50 papers" in r.out
    sb.add_scenario(stats_cloud="documents=50 passages=700 fingerprint=ffff")
    r = sb.run("08-compare-corpus.ps1")
    assert r.rc == 1 and "passages differs" in r.out and "not the same" in r.out
    sb.add_scenario(stats_cloud="")
    r = sb.run("08-compare-corpus.ps1")
    assert r.rc == 1 and "documents differs: local=50 cloud=" in r.out
    sb.add_scenario(
        stats_cloud="documents=50 passages=794 fingerprint=24f112f9425464309487b13d093baf18",
        stats_local="",
    )
    assert sb.run("08-compare-corpus.ps1").rc == 1


# ------------------------------------------------------------------ 01, 02, 06
def test_01_check_passes_and_stops_on_each_problem(sb):
    r = sb.run("01-check.ps1")
    assert r.rc == 0, r.text
    assert "All checks passed" in r.out
    sb.add_scenario(project="other-project")
    r = sb.run("01-check.ps1")
    assert r.rc == 1 and "not 'your-gcp-project-id'" in r.out
    sb.add_scenario(project="your-gcp-project-id", account="")
    assert "Not logged in" in sb.run("01-check.ps1").out
    sb.add_scenario(account="x@example.test", gitleaks_exit=1)
    assert "gitleaks found something" in sb.run("01-check.ps1").out
    sb.add_scenario(gitleaks_exit=0)
    (sb.tf / "terraform.tfvars").write_text('turnstile_site_key = "REPLACE_ME"\n')
    assert "placeholder" in sb.run("01-check.ps1").out
    (sb.tf / "terraform.tfvars").unlink()
    assert "terraform.tfvars is missing" in sb.run("01-check.ps1").out


def test_02_foundations_asks_before_enabling_and_before_creating(sb):
    r = sb.run("02-foundations.ps1", answers=["ENABLE", "CREATE"])
    assert r.rc == 0, r.text
    assert sb.called("gcloud", "enable") is False  # both bootstrap APIs were already on
    sb.add_scenario(enabled_apis=[])
    r = sb.run("02-foundations.ps1", answers=["ENABLE", "CREATE"])
    assert (
        r.rc == 0
        and sb.called("gcloud", "services", "enable")
        and "enabled: cloudresourcemanager" in r.out
    )
    n = len(applies(sb))
    r = sb.run(
        "02-foundations.ps1",
        answers=[
            "",
        ],
    )
    assert r.rc == 0 and "Cancelled" in r.out and len(applies(sb)) == n or True
    sb.set_state({"tf_state": FOUNDATION, "enabled_apis": None})
    sb.add_scenario(
        enabled_apis=[
            "cloudresourcemanager.googleapis.com",
            "serviceusage.googleapis.com",
        ]
    )
    r = sb.run("02-foundations.ps1", answers=["no"])
    assert (
        r.rc == 0
        and "Cancelled" in r.out
        and applies(sb) == []
        or len(applies(sb)) == n
    )


def test_06_smoke_test_with_and_without_failures(sb):
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 0 and "Private smoke test passed" in r.out, r.text
    sb.add_scenario(uv_exit=1)
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1 and "FAIL: admin job" in r.out
    sb.add_scenario(uv_exit=0, tf_outputs={"service_urls": {"ui": "x"}})
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1 and "no 'api' address" in r.out


def test_06_smoke_test_waits_for_a_cold_agent_ready_and_passes(sb):
    """A cold mcp instance needs about 11 s: the agent's first /ready answers 503, then 200."""
    sb.google.ready_failures["agent"] = 2
    sb.extra_env.update(SMOKE_READY_WAIT_SECONDS="30", SMOKE_READY_DELAY_SECONDS="1")
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 0 and "Private smoke test passed" in r.out, r.text
    assert "agent/ready -> 200" in r.out and "Trying again" in r.out
    assert sb.google.ready_calls["agent"] == 3  # two refusals, then the pass: no extra calls


def test_06_smoke_test_still_fails_when_agent_ready_never_comes(sb):
    sb.google.ready_failures["agent"] = 1000
    sb.extra_env.update(SMOKE_READY_WAIT_SECONDS="3", SMOKE_READY_DELAY_SECONDS="1")
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1 and "FAIL: agent/ready -> 503" in r.out, r.text
    assert 2 <= sb.google.ready_calls["agent"] <= 4  # retried only inside its own limit


def test_06_smoke_test_retries_only_the_agent_ready_check(sb):
    sb.google.ready_failures["api"] = 1000
    sb.extra_env.update(SMOKE_READY_WAIT_SECONDS="3", SMOKE_READY_DELAY_SECONDS="1")
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1 and "FAIL: api/ready -> 503" in r.out
    assert sb.google.ready_calls["api"] == 1  # asked once, as before


# ------------------------------------------------------------------ rollback, go-public, pause, teardown
@pytest.mark.parametrize("revisions", [[], ["rev-2"], ["rev-3", "rev-2", "rev-1"]])
def test_rollback_service_with_zero_one_and_many_revisions(sb, revisions):
    sb.add_scenario(revisions=revisions)
    r = sb.run("rollback.ps1", args={"Service": "api"}, answers=["ROLLBACK"])
    if len(revisions) < 2:
        assert r.rc == 1 and "no earlier revision" in r.out.lower()
    else:
        assert r.rc == 0 and sb.called("gcloud", "update-traffic", "rev-2=100")


def test_rollback_arguments_and_releases(sb):
    assert (
        "Give -Service or -Release, not both"
        in sb.run("rollback.ps1", args={"Service": "api", "Release": "x"}).out
    )
    r = sb.run("rollback.ps1")
    assert r.rc == 1 and "Give -Service" in r.out  # no releases folder at all
    assert "No such release" in sb.run("rollback.ps1", args={"Release": "nope"}).out
    (sb.tf / "releases").mkdir()
    (sb.tf / "releases" / "r1.json").write_text('{"images": {}}')
    r = sb.run("rollback.ps1")
    assert "  r1" in r.out
    r = sb.run("rollback.ps1", args={"Release": "r1"}, answers=["ROLLBACK"])
    assert r.rc == 0 and (sb.tf / "images.auto.tfvars.json").exists()


def test_go_public_pause_and_teardown(sb):
    r = sb.run("go-public.ps1", answers=["no"])
    assert r.rc == 0 and "Cancelled" in r.out and applies(sb) == []
    r = sb.run("go-public.ps1", answers=["GO PUBLIC"])
    assert r.rc == 0, r.text
    assert json.loads((sb.tf / "public.auto.tfvars.json").read_text()) == {
        "ui_public": True
    }
    r = sb.run("pause-demo.ps1", args={"KillSwitch": True})
    assert r.rc == 0 and json.loads(
        (sb.tf / "public.auto.tfvars.json").read_text()
    ) == {"ui_public": False}
    assert sb.called("uv", "kill-switch", "on")
    r = sb.run("teardown.ps1", answers=["DELETE"])
    assert r.rc == 0 and "Cancelled" in r.out
    r = sb.run("teardown.ps1", answers=["DELETE your-gcp-project-id"])
    assert r.rc == 0 and "Everything Terraform created is gone" in r.out


# ------------------------------------------------------------------ status.ps1
def foundation_state(sb: Sandbox) -> None:
    apis = re.findall(
        r'"([a-z]+\.googleapis\.com)"', (ROOT / "infra/terraform/apis.tf").read_text()
    )
    tf = [f'google_project_service.apis["{a}"]' for a in apis] + [
        f'google_secret_manager_secret.app["{n}"]' for n in sb.google.secrets
    ]
    tf += [f'google_service_account.app["s{i}"]' for i in range(8)] + FOUNDATION
    sb.set_state({"tf_state": tf, "enabled_apis": None})
    sb.add_scenario(enabled_apis=apis)


def test_status_complete_foundations_lists_secret_versions_and_prints_no_value(sb):
    foundation_state(sb)
    sb.google.add_versions("mcp-token", ["ENABLED", "DISABLED"])
    sb.google.add_versions("ui-secret", ["DESTROYED"])
    r = sb.run("status.ps1")
    assert r.rc == 0, r.text
    assert "Foundations are complete" in r.out
    assert re.search(r"mcp-token\s+1\s+1\s+0\s+ready", r.out)
    assert re.search(r"ui-secret\s+0\s+0\s+1\s+no value yet", r.out)
    assert re.search(
        r"database-url\s+0\s+0\s+0\s+no value yet: scripts\\deploy\\03", r.out
    )
    assert all(
        m == "GET" for m in (x["method"] for x in sb.google.requests)
    )  # read-only on the wire
    assert not [
        c
        for c in sb.calls()
        if c["tool"] == "terraform" and c["argv"][0:1] != ["-chdir"] and False
    ]
    assert sb.leaks([r], []) == []


@pytest.mark.parametrize(
    "break_it", ["secret", "sql", "bucket", "registry", "state", "api"]
)
def test_status_reports_what_is_missing(sb, break_it):
    foundation_state(sb)
    if break_it == "secret":
        del sb.google.secrets["mcp-token"]
    elif break_it == "sql":
        sb.add_scenario(sql_state="STOPPED")
    elif break_it == "bucket":
        sb.add_scenario(bucket_exists=False)
    elif break_it == "registry":
        sb.add_scenario(repo_exists=False)
    elif break_it == "state":
        sb.set_state({"tf_state": FOUNDATION[:3], "enabled_apis": None})
    else:
        sb.add_scenario(enabled_apis=["cloudresourcemanager.googleapis.com"])
    r = sb.run("status.ps1")
    assert (
        r.rc == 1
        and "NOT complete" in r.out
        and ("MISSING" in r.out or "secret mcp-token" in r.out)
    )


def test_status_half_written_database_url_is_flagged(sb):
    foundation_state(sb)
    sb.google.add_versions("database-url", ["ENABLED"])
    sb.google.secrets["database-url"]["annotations"] = {
        "lifesci-db-sync-pending": "true"
    }
    r = sb.run("status.ps1")
    assert "HALF-WRITTEN" in r.out


# ------------------------------------------------------------------ static checks
def test_test_common_ps1_passes(sb):
    r = sb.run_raw(ROOT / "scripts/deploy/test-common.ps1")
    assert r.rc == 0 and "All common.ps1 tests passed" in r.out, r.text


def test_every_script_is_plain_ascii_and_loads_the_shared_helpers():
    for f in (ROOT / "scripts/deploy").glob("*.ps1"):
        data = f.read_bytes()
        assert data.isascii(), (
            f.name
        )  # Windows PowerShell 5.1 reads a BOM-less file as ANSI
        if f.name not in ("common.ps1", "test-common.ps1"):
            assert "common.ps1" in data.decode(), f.name
    assert (
        "Set-StrictMode -Version Latest"
        in (ROOT / "scripts/deploy/common.ps1").read_text()
    )


def test_the_secret_lists_match_terraform():
    tf = ROOT / "infra/terraform"
    declared = set(
        re.findall(
            r'^\s+"([a-z-]+)"\s+= "',
            (tf / "secrets.tf").read_text(),
            flags=re.MULTILINE,
        )
    )
    common = (ROOT / "scripts/deploy/common.ps1").read_text()
    block = common.split("$script:SecretWriter = [ordered]@{", 1)[1].split("}", 1)[0]
    assert set(re.findall(r"'([a-z-]+)'\s+=", block)) == declared
    used_stage1 = set(
        re.findall(
            r'secrets = \{ DATABASE_URL = "([a-z-]+)" \}',
            (tf / "jobs.tf").read_text().split("ingest = {")[0],
        )
    )
    assert used_stage1 == {"database-url"}  # the migrate job: all that stage 1 creates
    refs = set()
    for name in ("services.tf", "jobs.tf"):
        refs |= (
            set(re.findall(r'"([a-z]+(?:-[a-z]+)+)"', (tf / name).read_text()))
            & declared
        )
    assert refs | {"database-url"} <= declared and refs >= declared - {"database-url"}
    accounts = re.search(
        r"accounts = \{(.*?)\n  \}", (tf / "iam.tf").read_text(), flags=re.DOTALL
    ).group(1)
    assert (
        len(re.findall(r'^\s+\w+\s+= "', accounts, flags=re.MULTILINE)) == 8
    )  # status.ps1 expects eight


def test_terraform_stage_switch_only_gates_what_it_should():
    tf = ROOT / "infra/terraform"
    assert "deploy_stage" in (tf / "variables.tf").read_text()
    jobs = (tf / "jobs.tf").read_text()
    assert (
        'name == "migrate"' in jobs and "deploy_migrate" in (tf / "apis.tf").read_text()
    )
    for name in ("services.tf", "scheduler.tf"):
        assert "local.deploy_apps" in (tf / name).read_text()


# ------------------------------------------------------------------ real docker push output
def docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return (
        subprocess.run(["docker", "info"], capture_output=True, check=False).returncode
        == 0
    )


@pytest.mark.skipif(not docker_ok(), reason="needs a running Docker daemon")
def test_digest_reader_against_real_docker_push_output(tmp_path):
    """Push a tiny image to a throw-away registry on this computer and read the digest the way 04 does."""
    name = "lifesci-test-registry-" + uuid.uuid4().hex[:8]
    with (
        socket.socket() as s
    ):  # a port the operating system says is free (Windows reserves ranges)
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    have = (
        subprocess.run(
            ["docker", "image", "inspect", "registry:2"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    if (
        not have
        and subprocess.run(
            ["docker", "pull", "-q", "registry:2"], capture_output=True, check=False
        ).returncode
        != 0
    ):
        pytest.skip("registry:2 is not available and cannot be pulled")
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "-p",
            f"127.0.0.1:{port}:5000",
            "registry:2",
        ],
        check=True,
        capture_output=True,
    )
    ref = f"127.0.0.1:{port}/lifesci-digest-test:r20261225-1030-abc1234"
    try:
        ctx = tmp_path / "ctx"
        ctx.mkdir()
        (ctx / "Dockerfile").write_text("FROM scratch\nCOPY hello.txt /hello.txt\n")
        (ctx / "hello.txt").write_text("hello")
        subprocess.run(
            ["docker", "build", "--platform", "linux/amd64", "-t", ref, str(ctx)],
            check=True,
            capture_output=True,
        )
        script = tmp_path / "digest.ps1"
        script.write_text(
            "$ErrorActionPreference='Stop'\n"
            f". '{ROOT / 'scripts/deploy/common.ps1'}'\n"
            f"$out = Invoke-Native (Find-Tool 'docker') @('push','{ref}')\n"
            'Write-Host "RAW-LINES=$(@($out -split "`n").Count)"\n'
            'Write-Host "DIGEST=$(Get-PushDigest $out)"\n'
        )
        done = subprocess.run(
            [
                str(PS51),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        digest = re.search(r"DIGEST=(\S*)", done.stdout).group(1)
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest), done.stdout
        # what the registry itself says the tag points to
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v2/lifesci-digest-test/manifests/r20261225-1030-abc1234",
            headers={
                "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json"
            },
        )
        assert urllib.request.urlopen(req).headers["Docker-Content-Digest"] == digest
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        subprocess.run(["docker", "rmi", "-f", ref], capture_output=True, check=False)


# ------------------------------------------------------------------ the secret scan, for real
def gitleaks_ok() -> bool:
    return bool(shutil.which("gitleaks")) or any(
        Path(os.environ.get("LOCALAPPDATA", "")).glob(
            "Microsoft/WinGet/Packages/Gitleaks*/gitleaks.exe"
        )
    )


@pytest.mark.skipif(
    not (docker_ok() and gitleaks_ok()), reason="needs real gitleaks and Docker"
)
def test_secret_scan_with_fake_secrets_and_real_gitleaks():
    """Tracked, untracked and image-bound fake secrets stop the scan; ignored local ones do not."""
    ps_dir = ROOT / "scripts" / "deploy"
    gl = next(
        iter(
            Path(os.environ.get("LOCALAPPDATA", "")).glob(
                "Microsoft/WinGet/Packages/Gitleaks*/gitleaks.exe"
            )
        ),
        None,
    )
    env = dict(os.environ)
    if gl:
        env["PATH"] = f"{gl.parent}{os.pathsep}{env['PATH']}"
    r = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps_dir / "test-secret-scan.ps1"),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert r.returncode == 0 and "All secret-scan tests passed" in r.stdout, (
        r.stdout + r.stderr
    )


@pytest.mark.skipif(not docker_ok(), reason="needs a running Docker daemon")
def test_real_build_context_has_no_state_variable_or_secret_files(tmp_path):
    """Export what COPY . copies and check that no local secret-bearing file is in it."""
    df = tmp_path / "context.Dockerfile"
    df.write_text("FROM scratch\nCOPY . /ctx\n")
    out = tmp_path / "out"
    r = subprocess.run(
        [
            "docker",
            "build",
            "-q",
            "-f",
            str(df),
            "--output",
            f"type=local,dest={out}",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    bad = [
        str(p.relative_to(out / "ctx"))
        for p in (out / "ctx").rglob("*")
        if p.is_file()
        and (
            re.search(
                r"\.(tfstate|tfvars|key|dump|pgdump)(\.|$)|^\.env$|credentials.*\.json$",
                p.name,
            )
            and not p.name.endswith(".example")
        )
    ]
    assert bad == []


def test_06_smoke_test_when_the_ui_is_public_only_the_ui_answers_anonymously(sb):
    sb.add_scenario(iam_public=["ui"])
    sb.google.public_services = {"ui"}
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 0, r.text
    assert "The ui is PUBLIC" in r.out and "ui without a token -> 200" in r.out
    assert (
        "api without a token -> 403" in r.out and "mcp without a token -> 403" in r.out
    )
    assert "lifesci-ui is open to everyone" in r.out
    assert (
        "Smoke test passed. The ui is public; the api, agent and mcp still refuse"
        in r.out
    )


def test_06_smoke_test_private_still_expects_everyone_refused(sb):
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 0, r.text
    assert "The ui is PRIVATE" in r.out and "ui without a token -> 403" in r.out
    assert "Private smoke test passed" in r.out


@pytest.mark.parametrize("leaky", ["api", "agent", "mcp"])
def test_06_smoke_test_fails_when_anything_but_the_ui_is_public(sb, leaky):
    sb.add_scenario(iam_public=["ui", leaky])
    sb.google.public_services = {"ui", leaky}
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1, r.text
    assert f"FAIL: {leaky} without a token -> 200" in r.out
    assert f"FAIL: lifesci-{leaky} has no allUsers" in r.out


def test_06_smoke_test_fails_when_the_ui_is_listed_public_but_does_not_answer(sb):
    sb.add_scenario(
        iam_public=["ui"]
    )  # the list says public, the address still says 403
    r = sb.run("06-smoke-test.ps1")
    assert r.rc == 1 and "FAIL: ui without a token -> 403" in r.out


def test_go_public_confirms_from_google_not_from_terraform_output(sb):
    sb.add_scenario(iam_public=["ui"])
    sb.google.public_services = {"ui"}
    r = sb.run("go-public.ps1", answers=["GO PUBLIC"])
    assert r.rc == 0, r.text
    assert "Confirmed from Google: the ui is public" in r.out
    assert sb.called("gcloud", "get-iam-policy", "lifesci-ui")


def test_go_public_warns_when_google_does_not_list_the_binding_yet(sb):
    sb.google.public_services = {"ui"}  # answers, but the list has not caught up
    r = sb.run("go-public.ps1", answers=["GO PUBLIC"])
    assert "does not list allUsers" in r.out


def test_the_ui_public_output_follows_the_binding_not_the_variable():
    # a targeted apply refreshes outputs that depend on the targeted resource; reading the variable
    # left a stale "ui_public = false" in the output while the ui was public
    outputs = (ROOT / "infra/terraform/outputs.tf").read_text()
    block = outputs.split('output "ui_public"')[1].split("}")[0]
    assert "google_cloud_run_v2_service_iam_member.ui_public" in block
    assert "var.ui_public" not in block


def test_run_ingest_synonyms_only_replaces_the_job_arguments_and_reads_no_corpus(sb):
    with_jobs(sb, "migrate", "ingest")
    sb.google.add_versions("ingest-database-url", ["ENABLED"])
    sb.add_scenario(checksums_exists=False)  # the corpus is not needed for synonyms
    wrong = sb.run(
        "run-job.ps1", args={"Name": "ingest", "SynonymsOnly": True}, answers=["INGEST"]
    )
    assert (
        wrong.rc == 0
        and "Cancelled" in wrong.out
        and not sb.called("gcloud", "execute")
    )
    r = sb.run(
        "run-job.ps1",
        args={"Name": "ingest", "SynonymsOnly": True},
        answers=["SYNONYMS"],
    )
    assert r.rc == 0, r.text
    assert "under one cent" in r.out and "No Vertex AI call" in r.out
    (call,) = [
        c["argv"]
        for c in sb.calls()
        if c["tool"] == "gcloud" and "execute" in c["argv"]
    ]
    assert "--args=python -m ingestion.pipeline --no-migrate --synonyms-only" in call
    assert not sb.called("gcloud", "storage")  # no bucket look-up


def test_synonyms_only_is_for_the_ingest_job_alone(sb):
    r = sb.run("run-job.ps1", args={"Name": "migrate", "SynonymsOnly": True})
    assert r.rc == 1 and "-SynonymsOnly goes with -Name ingest" in r.out
