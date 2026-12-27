"""Run an operator command in the cloud: start the `lifesci-admin` Cloud Run Job and print its log.

    uv run python -m api.admin --remote link create --label "Acme Bio"
    uv run python -m api.admin --remote kill-switch on

The job runs `python -m api.admin <args>` inside the VPC with the database URL from Secret Manager.
Only labels, setting names, numbers and hashes pass through the job's arguments and log, never a
secret:  `link create` makes the link secret on this computer, sends the job its SHA-256 and a link
id, and builds the link here, so the secret is never in a job argument, a log or a Cloud Run
setting. Values are checked against a short safe character set, and the arguments travel in a
temporary flags file, so no shell ever sees them.

Environment: GCP_PROJECT_ID (or the gcloud default project), GCP_REGION (default us-central1),
ADMIN_JOB (default lifesci-admin), PUBLIC_UI_URL (https, needed for `link create`).
"""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from cloudauth.tools import ToolError, find_tool, run_tool

SAFE_VALUE = re.compile(r"^[A-Za-z0-9 ._:+@-]{1,100}$")
JOB_DEFAULT = "lifesci-admin"
REGION_DEFAULT = "us-central1"
LOG_ATTEMPTS = 8
LOG_WAIT_SECONDS = 4.0

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class RemoteError(Exception):
    """The remote command could not be started or failed. The message is safe to print."""


def default_runner(argv: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    try:
        return run_tool(list(argv), capture_output=True, text=True, check=False)
    except ToolError as exc:
        raise RemoteError(str(exc)) from exc


def check_values(values: Sequence[str]) -> None:
    for value in values:
        if not SAFE_VALUE.match(value):
            raise RemoteError(
                "a value may only use letters, digits, space and . _ : + @ - (1 to 100 characters)"
            )


def prepare(
    argv: Sequence[str], env: Mapping[str, str]
) -> tuple[list[str], str | None]:
    """The job's arguments, and for `link create` the link to show afterwards.

    The link secret is made here. `argv` is the command as typed after --remote."""
    args = list(argv)
    check_values([a for a in args if not a.startswith("--")])
    if args[:2] != ["link", "create"]:
        if "--base-url" in args or "--secret-sha256" in args or "--link-id" in args:
            raise RemoteError("those options are only for the job itself")
        return args, None
    if "--link-id" in args or "--secret-sha256" in args:
        raise RemoteError("the link id and secret hash are made for you")
    base = ""
    if "--base-url" in args:
        at = args.index("--base-url")
        base = args[at + 1] if at + 1 < len(args) else ""
        del args[at : at + 2]
    base = base or env.get("PUBLIC_UI_URL", "")
    if not base.startswith("https://") or not re.match(
        r"^https://[A-Za-z0-9.-]+/?$", base
    ):
        raise RemoteError(
            "set PUBLIC_UI_URL to the https address of the ui service (see the runbook)"
        )
    link_id = uuid.uuid4()
    secret = secrets.token_urlsafe(32)
    args += [
        "--link-id",
        str(link_id),
        "--secret-sha256",
        hashlib.sha256(secret.encode()).hexdigest(),
    ]
    return args, f"{base.rstrip('/')}/#k={link_id}.{secret}"


def gcloud_path() -> str:
    try:
        return find_tool("gcloud")
    except ToolError as exc:
        raise RemoteError(str(exc)) from exc


def log_filter(job: str, execution: str) -> str:
    return (
        'resource.type="cloud_run_job" AND '
        f'resource.labels.job_name="{job}" AND '
        f'labels."run.googleapis.com/execution_name"="{execution}"'
    )


def run_remote(
    argv: Sequence[str],
    env: Mapping[str, str],
    out: Callable[[str], None] = print,
    runner: Runner = default_runner,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args, link = prepare(argv, env)
    project = env.get("GCP_PROJECT_ID", "")
    region = env.get("GCP_REGION", REGION_DEFAULT)
    job = env.get("ADMIN_JOB", JOB_DEFAULT)
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
        raise RemoteError("set GCP_PROJECT_ID to the project id")
    if not re.fullmatch(r"[a-z0-9-]+", region) or not re.fullmatch(r"[a-z0-9-]+", job):
        raise RemoteError("GCP_REGION or ADMIN_JOB has odd characters")
    gcloud = gcloud_path()
    scope = ["--project", project, "--region", region]
    with tempfile.TemporaryDirectory() as folder:
        flags = Path(folder) / "args.json"
        flags.write_text(json.dumps({"--args": args}), encoding="utf-8")
        started = runner(
            [
                gcloud,
                "run",
                "jobs",
                "execute",
                job,
                *scope,
                "--wait",
                f"--flags-file={flags}",
            ]
        )
    if started.returncode != 0:
        # Only gcloud's own error text, which holds no arguments of ours beyond the job name.
        raise RemoteError(
            "the job failed or could not start; see the job's log in the console"
        )
    listed = runner(
        [
            gcloud,
            "run",
            "jobs",
            "executions",
            "list",
            "--job",
            job,
            *scope,
            "--limit",
            "1",
            "--sort-by=~metadata.creationTimestamp",
            "--format=value(metadata.name)",
        ]
    )
    execution = listed.stdout.strip().splitlines()[-1] if listed.stdout.strip() else ""
    if not re.fullmatch(r"[a-z0-9-]+", execution):
        raise RemoteError("the job ran, but its execution name could not be read")
    lines: list[str] = []
    for _ in range(LOG_ATTEMPTS):  # logs arrive a few seconds late
        read = runner(
            [
                gcloud,
                "logging",
                "read",
                log_filter(job, execution),
                "--project",
                project,
                "--order=asc",
                "--freshness=1h",
                "--format=value(textPayload)",
            ]
        )
        lines = [ln for ln in read.stdout.splitlines() if ln.strip()]
        if lines:
            break
        sleep(LOG_WAIT_SECONDS)
    for line in lines:
        out(line)
    if link:
        out("Copy it now. It is shown only once and cannot be recovered:")
        out(link)
    return 0


def main(argv: Sequence[str], env: Mapping[str, str] | None = None) -> int:
    try:
        return run_remote(argv, env if env is not None else os.environ)
    except RemoteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
