"""Fake gcloud, terraform, docker, gitleaks and uv for the deployment-script tests.

Run as:  python fake_cli.py <tool> <arguments...>  (the .cmd shims do this).
State lives in $FAKE_DIR: scenario.json (what the test wants), state.json (what the fake
"cloud" holds, for example the Terraform state), calls.jsonl (every command line, for the
no-secret-on-a-command-line proof). Nothing here talks to a real service; the only network
traffic is to the fake Google server named by $FAKE_API.
"""

import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

FAKE = Path(os.environ["FAKE_DIR"])
DEFAULTS = {
    "account": "tester@example.test",
    "project": "your-gcp-project-id",
    "gcloud_stderr_noise": True,
    "enabled_apis": [
        "cloudresourcemanager.googleapis.com",
        "serviceusage.googleapis.com",
    ],
    "tf_outputs": {},
    "job_exit": {},
    "migrate_writes_secrets": True,
    "docker_build_exit": 0,
    "docker_push": "ok",
    "gitleaks_exit": 0,
    "uv_exit": 0,
    "bucket_objects": 51,
    "checksums_exists": True,
    "stats_local": "documents=50 passages=794 fingerprint=24f112f9425464309487b13d093baf18",
    "stats_cloud": "documents=50 passages=794 fingerprint=24f112f9425464309487b13d093baf18",
    "plan_extra": [],
    "apply_exit": 0,
    "revisions": [],
    "sql_state": "RUNNABLE",
    "bucket_exists": True,
    "repo_exists": True,
    "state_missing": False,
    "backups": [
        {
            "id": "1798250851636",
            "type": "AUTOMATED",
            "status": "SUCCESSFUL",
            "windowStartTime": "2026-12-26T02:07:31.636+00:00",
            "endTime": "2026-12-26T02:07:46.602Z",
        },
        {
            "id": "1798254000000",
            "type": "AUTOMATED",
            "status": "SUCCESSFUL",
            "windowStartTime": "2026-12-26T03:00:00.000+00:00",
            "endTime": "2026-12-26T05:39:35.456Z",
        },
    ],
}
STAGE1 = ['google_cloud_run_v2_job.ops["migrate"]']
STAGE2 = (
    [f'google_cloud_run_v2_service.app["{n}"]' for n in ("ui", "api", "agent", "mcp")]
    + [f'google_cloud_run_v2_job.ops["{n}"]' for n in ("ingest", "admin")]
    + [f'google_cloud_run_v2_job.maintenance["{n}"]' for n in ("sweep", "retention")]
    + [f'google_cloud_scheduler_job.maintenance["{n}"]' for n in ("sweep", "retention")]
)


def scenario() -> dict:
    data = dict(DEFAULTS)
    path = FAKE / "scenario.json"
    if path.exists():
        data.update(json.loads(path.read_text()))
    return data


def state() -> dict:
    path = FAKE / "state.json"
    return (
        json.loads(path.read_text())
        if path.exists()
        else {"tf_state": [], "enabled_apis": None}
    )


def save_state(st: dict) -> None:
    (FAKE / "state.json").write_text(json.dumps(st))


def out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def err(text: str) -> None:
    sys.stderr.write(text + "\n")


def admin(path: str) -> None:
    api = os.environ.get("FAKE_API")
    if api:
        req = urllib.request.Request(api + path, method="POST", data=b"{}")
        urllib.request.urlopen(req).read()


REAL_SQL = {
    "name": "lifesci-pg",
    "databaseVersion": "POSTGRES_17",
    "ipAddresses": [{"ipAddress": "10.1.2.3", "type": "PRIVATE"}],
    "settings": {
        "tier": "db-g1-small",
        "edition": "ENTERPRISE",
        "dataDiskSizeGb": "10",
        "backupConfiguration": {"enabled": True, "pointInTimeRecoveryEnabled": True},
        "ipConfiguration": {
            "ipv4Enabled": False,
            "privateNetwork": "projects/your-gcp-project-id/global/networks/lifesci",
        },
    },
}
DRILL_REPORT = [
    "DRILLREPORT ext {s} plpgsql 1.0",
    "DRILLREPORT ext {s} vector 0.8.0",
    "DRILLREPORT mig {s} 009_app_roles.sql 9",
    "DRILLREPORT tbl {s} knowledge.documents 50",
    "DRILLREPORT tbl {s} knowledge.passages 794",
    "DRILLREPORT tbl {s} app.runs {runs}",
    "DRILLREPORT fp {s} 50 794 24f112f9425464309487b13d093baf18",
]


def report_lines(sc: dict) -> list[str]:
    if "drill_lines" in sc:
        return list(sc["drill_lines"]) + ["DRILLREPORT done"]
    lines = [x.format(s="live", runs=120) for x in DRILL_REPORT]
    lines += [x.format(s="drill", runs=100) for x in DRILL_REPORT]
    return lines + ["DRILLREPORT done"]


def drill_gcloud(a: list[str], sc: dict) -> int | None:
    """The Cloud SQL and job commands of restore-drill.ps1. None: not a drill command."""
    st = state()
    drill = st.setdefault("drill", {"instances": {}, "jobs": []})
    fmt = next((x for x in a if x.startswith("--format=")), "")
    if a[:3] == ["sql", "instances", "describe"] and (
        fmt == "--format=json" or fmt == "--format=value(name)"
    ):
        name = a[3]
        if name == "lifesci-pg":
            doc = dict(REAL_SQL, state=sc["sql_state"])
            doc.update(sc.get("real_sql", {}))
        elif name in drill["instances"]:
            doc = drill["instances"][name]
        else:
            err(f"ERROR: The Cloud SQL instance does not exist: {name}")
            return 1
        out(doc["name"] if fmt == "--format=value(name)" else json.dumps(doc))
        return 0
    if a[:3] == ["sql", "backups", "list"]:
        out(json.dumps(sc["backups"]))
        return 0
    if a[:3] == ["sql", "backups", "describe"]:
        out(json.dumps({"id": a[3], "maxChargeableBytes": "6650944"}))
        return 0
    if a[:3] == ["sql", "instances", "create"]:
        if sc.get("drill_fail") == "create":
            err("ERROR: create failed")
            return 1
        doc = json.loads(json.dumps(REAL_SQL))
        doc.update(
            name=a[3],
            state="RUNNABLE",
            ipAddresses=[{"ipAddress": "10.40.91.9", "type": "PRIVATE"}],
        )
        if sc.get("drill_fail") == "public_ip":
            doc["ipAddresses"].append({"ipAddress": "34.1.2.3", "type": "PRIMARY"})
        drill["instances"][a[3]] = doc
        save_state(st)
        out(f"Created [{a[3]}].")
        return 0
    if a[:3] == ["sql", "backups", "restore"]:
        if sc.get("drill_fail") == "restore":
            err("ERROR: restore failed")
            return 1
        out("Restored.")
        return 0
    if a[:3] == ["sql", "instances", "delete"]:
        if (
            a[3] == "lifesci-pg"
        ):  # the fake refuses it as the real cloud's lock would not
            err("fake gcloud: deleting the real database")
            return 9
        drill["instances"].pop(a[3], None)
        save_state(st)
        return 0
    if a[:3] == ["run", "jobs", "deploy"]:
        if a[3] == "lifesci-netcheck" and sc.get("netcheck_fail") == "deploy":
            err("ERROR: could not create the job")
            return 1
        if a[3] not in drill["jobs"]:
            drill["jobs"].append(a[3])
        save_state(st)
        return 0
    if a[:3] == ["run", "jobs", "describe"]:
        return 0 if a[3] in drill["jobs"] else 1
    if a[:3] == ["run", "jobs", "delete"]:
        if a[3] in drill["jobs"]:
            drill["jobs"].remove(a[3])
        save_state(st)
        return 0
    if a[:4] == ["run", "jobs", "executions", "list"] and "lifesci-netcheck" in a:
        out("lifesci-netcheck-xk4fz")
        return 0
    if a[:4] == ["run", "jobs", "executions", "list"]:
        # an older run, then the newest, listed oldest first (gcloud's own order is not relied on)
        out("lifesci-drill-compare-old01\t2026-12-26T20:00:00.000000Z")
        out("lifesci-drill-compare-abc12\t2026-12-27T01:00:00.000000Z")
        return 0
    if a[:2] == ["logging", "read"]:
        # Like the real thing: the filter must still carry its double quotes when it arrives.
        # Windows PowerShell 5.1 strips them unless the script escapes them, and then nothing matches.
        flt = a[2]
        if sc.get("no_logs"):
            return 0
        if 'job_name="lifesci-netcheck"' in flt:
            if 'execution_name"="lifesci-netcheck-xk4fz"' not in flt:
                return 0
            # the job's own lines, mixed with log noise that must never be shown
            out("Container called exit(0).")
            for text in sc.get(
                "netcheck_lines",
                ["NETCHECK net 3f9a1c 1", "NETCHECK net b07e22 1", "NETCHECK rows 2"],
            ):
                out(text)
            out("NETCHECK done")
            return 0
        if (
            'job_name="lifesci-drill-compare"' not in flt
            or 'execution_name"="lifesci-drill-compare-abc12"' not in flt
        ):
            return 0
        for text in report_lines(sc):
            out(text)
        return 0
    return None


def gcloud(a: list[str], sc: dict) -> int:
    if sc["gcloud_stderr_noise"]:
        err("Updates are available for some Google Cloud CLI components.")
    handled = drill_gcloud(a, sc)
    if handled is not None:
        return handled
    key = " ".join(a[:3])
    if a[:2] == ["config", "get-value"]:
        value = sc["account"] if a[2] == "account" else sc["project"]
        if value:
            out(value)
        else:
            err("(unset)")
        return 0
    if a[:2] == ["auth", "print-access-token"]:
        out(os.environ["FAKE_TOKEN"])
        return 0
    if a[:2] == ["auth", "print-identity-token"]:
        out("fake-identity-token")
        return 0
    if a[:2] == ["auth", "configure-docker"]:
        return 0
    if a[:2] == ["auth", "application-default"]:
        out("fake-adc-token")
        return 0
    if a[:2] == ["services", "list"]:
        st = state()
        for api in (
            st["enabled_apis"] if st["enabled_apis"] is not None else sc["enabled_apis"]
        ):
            out(api)
        return 0
    if a[:2] == ["services", "enable"]:
        st = state()
        cur = (
            st["enabled_apis"]
            if st["enabled_apis"] is not None
            else list(sc["enabled_apis"])
        )
        st["enabled_apis"] = cur + [x for x in a[2:] if x.endswith(".googleapis.com")]
        save_state(st)
        return 0
    if a[:2] == ["projects", "describe"]:
        out("ACTIVE")
        return 0
    if a[:2] == ["billing", "projects"]:
        out("True")
        return 0
    if a[:2] == ["resource-manager", "org-policies"]:
        err("ERROR: policy not set")
        return 1
    if a[:3] == ["sql", "instances", "describe"]:
        out(sc["sql_state"])
        return 0
    if a[:3] == ["storage", "buckets", "describe"]:
        return 0 if sc["bucket_exists"] else 1
    if a[:3] == ["artifacts", "repositories", "describe"]:
        return 0 if sc["repo_exists"] else 1
    if a[:3] == ["run", "jobs", "list"]:
        for addr in state()["tf_state"]:
            if addr.startswith("google_cloud_run_v2_job."):
                out("lifesci-" + addr.split('"')[1])
        return 0
    if a[:3] == ["run", "jobs", "execute"]:
        name = a[3].removeprefix("lifesci-")
        code = sc["job_exit"].get(name, 0)
        if code == 0 and name == "migrate" and sc["migrate_writes_secrets"]:
            admin("/__admin/migrate-ran")
        out(f"Execution of {a[3]} finished with code {code}")
        return code
    if a[:3] == ["run", "services", "get-iam-policy"]:
        members = ["serviceAccount:x@example.test"]
        if a[3].removeprefix("lifesci-") in sc.get("iam_public", []):
            members.append("allUsers")
        out(";".join(members))
        return 0
    if a[:3] == ["run", "revisions", "list"]:
        for r in sc["revisions"]:
            out(r)
        return 0
    if a[:3] == ["run", "services", "update-traffic"]:
        return 0
    if a[:2] == ["storage", "ls"]:
        target = next(x for x in a if x.startswith("gs://"))
        if target.endswith("checksums.json"):
            return 0 if sc["checksums_exists"] else 1
        for i in range(sc["bucket_objects"]):
            out(f"      1234  2026-12-25T10:00:00Z  {target}file{i}.xml")
        out(f"TOTAL: {sc['bucket_objects']} objects, 1 B")
        return 0
    err(f"fake gcloud: unsupported command: {key}")
    return 2


def plan_changes(st: dict, sc: dict, stage: int) -> list[dict]:
    desired = set(STAGE1 + (STAGE2 if stage >= 2 else []))
    current = set(st["tf_state"])
    managed = set(STAGE1 + STAGE2)
    changes = [{"address": a, "actions": ["create"]} for a in sorted(desired - current)]
    changes += [
        {"address": a, "actions": ["delete"]}
        for a in sorted((current & managed) - desired)
    ]
    return changes + sc["plan_extra"]


def terraform(a: list[str], sc: dict) -> int:
    tfdir = Path(".")
    if a and a[0].startswith("-chdir="):
        tfdir = Path(a.pop(0).split("=", 1)[1])
    cmd = a[0]
    if cmd in ("init", "fmt", "validate"):
        return 0
    st = state()
    if cmd == "output":
        name = a[-1]
        value = sc["tf_outputs"].get(name)
        if value is None:
            err(f'Error: Output "{name}" not found')
            return 1
        out(json.dumps(value) if "-json" in a else str(value))
        return 0
    if cmd == "state":
        if sc["state_missing"] or not st["tf_state"]:
            err("No state file was found!")
            return 1
        for addr in st["tf_state"]:
            out(addr)
        return 0
    if cmd == "plan":
        stage = 0  # 0: a foundations plan (02-foundations.ps1 passes no stage)
        for i, x in enumerate(a):
            if x == "-var" and a[i + 1].startswith("deploy_stage="):
                stage = int(a[i + 1].split("=")[1])
        changes = plan_changes(st, sc, stage) if stage else list(sc["plan_extra"])
        for c in changes:
            out(f"  # {c['address']} will be {','.join(c['actions'])}")
        out(f"Plan: {len(changes)} changes")
        outfile = [x.split("=", 1)[1] for x in a if x.startswith("-out=")]
        if outfile:
            (tfdir / outfile[0]).write_text(json.dumps({"changes": changes}))
        if "-detailed-exitcode" in a:
            return 2 if changes else 0
        return 0
    if cmd == "show":
        plan = tfdir / a[-1]
        if not plan.exists():
            err("Error: no such plan file")
            return 1
        changes = json.loads(plan.read_text())["changes"]
        doc: dict = {
            "format_version": "1.2",
            "terraform_version": "1.17.3",
            "variables": {},
        }
        if changes:
            doc["resource_changes"] = [
                {"address": c["address"], "change": {"actions": c["actions"]}}
                for c in changes
            ]
        out(json.dumps(doc))
        return 0
    if cmd == "apply":
        if sc["apply_exit"]:
            err("Error: apply failed")
            return sc["apply_exit"]
        planned = [x for x in a if x.endswith(".tfplan")]
        if planned:
            changes = json.loads((tfdir / planned[0]).read_text())["changes"]
            for c in changes:
                if "create" in c["actions"] and c["address"] not in st["tf_state"]:
                    st["tf_state"].append(c["address"])
                if "delete" in c["actions"] and c["address"] in st["tf_state"]:
                    st["tf_state"].remove(c["address"])
            save_state(st)
        out("Apply complete!")
        return 0
    if cmd == "destroy":
        st["tf_state"] = []
        save_state(st)
        out("Destroy complete!")
        return 0
    err(f"fake terraform: unsupported command {cmd}")
    return 2


def docker(a: list[str], sc: dict) -> int:
    if a[0] == "build":
        for x in a:  # the secret scan exports the build context: give it an empty one
            if x.startswith("type=local,dest="):
                Path(x.split("dest=", 1)[1]).mkdir(parents=True, exist_ok=True)
                return 0
        return sc["docker_build_exit"]
    if a[0] == "push":
        ref = a[1]
        digest = "sha256:" + hashlib.sha256(ref.encode()).hexdigest()
        mode = sc["docker_push"]
        if mode == "fail":
            err("denied: permission denied")
            return 1
        out(f"The push refers to repository [{ref.split(':')[0]}]")
        out("5f70bf18a086: Pushed")
        if mode == "ok":
            out(f"{ref.split(':')[1]}: digest: {digest} size: 1234")
        elif mode == "two":
            other = "sha256:" + hashlib.sha256(b"other" + ref.encode()).hexdigest()
            out(f"{ref.split(':')[1]}: digest: {digest} size: 1234")
            out(f"latest: digest: {other} size: 1234")
        return 0
    if a[0] == "compose":
        out(sc["stats_local"])
        return 0
    err("fake docker: unsupported")
    return 2


def uv(a: list[str], sc: dict) -> int:
    if sc["uv_exit"]:
        err("fake uv: failed")
        return sc["uv_exit"]
    if "api.admin" in a and "stats" in a:
        out(sc["stats_cloud"])
    else:
        out("50 files verified")
    return 0


def main() -> int:
    tool, args = sys.argv[1], sys.argv[2:]
    with (FAKE / "calls.jsonl").open("a") as log:
        log.write(json.dumps({"tool": tool, "argv": args}) + "\n")
    sc = scenario()
    if tool == "gcloud":
        return gcloud(args, sc)
    if tool == "terraform":
        return terraform(args, sc)
    if tool == "docker":
        return docker(args, sc)
    if tool == "gitleaks":
        return sc["gitleaks_exit"]
    if tool == "uv":
        return uv(args, sc)
    err("unknown fake tool")
    return 2


if __name__ == "__main__":
    sys.exit(main())
