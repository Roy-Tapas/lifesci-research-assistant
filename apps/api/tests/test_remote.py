"""Operator commands as a Cloud Run Job (api.remote): the secret stays on the laptop."""

import hashlib
import json
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from api import admin, remote

ENV = {
    "GCP_PROJECT_ID": "your-gcp-project-id",
    "PUBLIC_UI_URL": "https://lifesci-ui-abc.us-central1.run.app",
}


def result(code: int = 0, out: str = "") -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess([], code, stdout=out, stderr="")


class Recorder:
    def __init__(self, logs: list[str] | None = None, start_code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.flags: dict[str, Any] = {}
        self.logs = (
            logs if logs is not None else ["[database 10.0.0.3:5432/lifesci]", "done"]
        )
        self.start_code = start_code

    def __call__(self, argv: Any) -> "subprocess.CompletedProcess[str]":
        argv = list(argv)
        self.calls.append(argv)
        if "execute" in argv:
            path = next(a for a in argv if a.startswith("--flags-file=")).split("=", 1)[
                1
            ]
            self.flags = json.loads(Path(path).read_text(encoding="utf-8"))
            return result(self.start_code)
        if "executions" in argv:
            return result(0, "lifesci-admin-x7k2p\n")
        return result(0, "\n".join(self.logs))


@pytest.fixture(autouse=True)
def fake_gcloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote, "gcloud_path", lambda: "gcloud")


def run(argv: list[str], rec: Recorder) -> list[str]:
    lines: list[str] = []
    code = remote.run_remote(argv, ENV, lines.append, rec, lambda s: None)
    assert code == 0
    return lines


def test_kill_switch_runs_the_job_and_prints_its_log() -> None:
    rec = Recorder()
    lines = run(["kill-switch", "on"], rec)
    assert rec.flags == {"--args": ["kill-switch", "on"]}
    assert lines == ["[database 10.0.0.3:5432/lifesci]", "done"]
    execute = rec.calls[0]
    assert execute[:5] == ["gcloud", "run", "jobs", "execute", "lifesci-admin"]
    assert "--wait" in execute and "--project" in execute


def test_link_create_keeps_the_secret_on_the_laptop() -> None:
    rec = Recorder()
    lines = run(["link", "create", "--label", "Acme Bio"], rec)
    args = rec.flags["--args"]
    sent = " ".join(args)
    link = lines[-1]
    match = re.fullmatch(
        r"https://lifesci-ui-abc\.us-central1\.run\.app/#k=([0-9a-f-]{36})\.(\S+)", link
    )
    assert match
    link_id, secret = match.groups()
    assert args[args.index("--link-id") + 1] == link_id
    assert (
        args[args.index("--secret-sha256") + 1]
        == hashlib.sha256(secret.encode()).hexdigest()
    )
    assert secret not in sent and secret not in " ".join(" ".join(c) for c in rec.calls)
    assert not any(secret in line for line in lines[:-1])
    uuid.UUID(link_id)


def test_values_outside_the_safe_set_are_refused() -> None:
    for bad in ["Acme; rm", "a" * 101, "x$(y)", 'q"q', "a%PATH%", "a^b", ""]:
        with pytest.raises(remote.RemoteError):
            remote.prepare(["link", "revoke", "--label", bad], ENV)


def test_link_create_needs_an_https_ui_address() -> None:
    for url in [
        "",
        "http://x.run.app",
        "https://x.run.app/path?q=1",
        "https://x.run.app@evil.com",
    ]:
        with pytest.raises(remote.RemoteError):
            remote.prepare(["link", "create", "--label", "A"], {"PUBLIC_UI_URL": url})


def test_internal_options_cannot_be_given() -> None:
    for extra in (["--secret-sha256", "a" * 64], ["--link-id", str(uuid.uuid4())]):
        with pytest.raises(remote.RemoteError):
            remote.prepare(["link", "create", "--label", "A", *extra], ENV)
    with pytest.raises(remote.RemoteError):
        remote.prepare(["link", "revoke", "--label", "A", "--secret-sha256", "x"], ENV)


def test_a_failed_job_is_reported_without_arguments() -> None:
    rec = Recorder(start_code=1)
    with pytest.raises(remote.RemoteError) as info:
        remote.run_remote(
            ["setting", "public_visitor_limit", "5"], ENV, print, rec, lambda s: None
        )
    assert "public_visitor_limit" not in str(info.value)


def test_waits_for_late_logs() -> None:
    sleeps: list[float] = []
    rec = Recorder(logs=[])
    remote.run_remote(["link", "report"], ENV, lambda s: None, rec, sleeps.append)
    assert len(sleeps) == remote.LOG_ATTEMPTS


def test_missing_project_is_an_error() -> None:
    with pytest.raises(remote.RemoteError):
        remote.run_remote(["link", "report"], {}, print, Recorder(), lambda s: None)


def test_main_returns_2_on_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        remote.main(
            ["link", "create", "--label", "A"], {"GCP_PROJECT_ID": "your-gcp-project-id"}
        )
        == 2
    )
    assert "PUBLIC_UI_URL" in capsys.readouterr().err


# The job side of link create


def test_create_link_with_a_precomputed_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class Conn:
        def execute(self, query: str, params: tuple[Any, ...] = ()) -> Any:
            executed.append((query, params))

            class Row:
                def fetchone(self) -> tuple[str]:
                    return ("2027-01-08",)  # type: ignore[return-value]

            return Row()

        def commit(self) -> None: ...

    link_id = uuid.uuid4()
    digest = "ab" * 32
    made = admin.create_link(Conn(), "Acme", link_id=link_id, secret_sha256=digest)  # type: ignore[arg-type]
    assert made.url == "" and made.link_id == link_id
    assert executed[0][1][2] == digest
    with pytest.raises(admin.AdminError):
        admin.create_link(Conn(), "Acme", link_id=link_id)  # type: ignore[arg-type]
    with pytest.raises(admin.AdminError):
        admin.create_link(Conn(), "Acme", link_id=link_id, secret_sha256="nothex")  # type: ignore[arg-type]


def test_every_remote_gcloud_call_survives_the_real_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real argument lists (quotes in the log filter included) through run_tool, no mocks of it."""
    root = tmp_path / "my user" / "Cloud SDK" / "google-cloud-sdk"
    (root / "bin").mkdir(parents=True)
    (root / "lib").mkdir()
    cmd = root / "bin" / "gcloud.cmd"
    cmd.write_text("@echo off\r\nexit /b 99\r\n")
    cmd.chmod(0o755)
    (root / "lib" / "gcloud.py").write_text(
        "import json, os, sys\n"
        "open(os.environ['FAKE_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('lifesci-admin-abc12' if 'executions' in sys.argv else 'job log line' "
        "if 'logging' in sys.argv else '')\n",
        encoding="utf-8",
    )
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("CLOUDSDK_PYTHON", sys.executable)
    monkeypatch.setattr(remote, "gcloud_path", lambda: str(cmd))
    shown: list[str] = []
    assert remote.run_remote(["kill-switch", "on"], ENV, out=shown.append) == 0
    assert shown == ["job log line"]
    calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [c[0:3] for c in calls] == [
        ["run", "jobs", "execute"],
        ["run", "jobs", "executions"],
        ["logging", "read", remote.log_filter("lifesci-admin", "lifesci-admin-abc12")],
    ]
    assert '"' in calls[2][2]  # the quotes that cmd.exe could not take arrive intact
    assert "--format=value(textPayload)" in calls[2]
    assert "--format=value(metadata.name)" in calls[1]
    assert "--sort-by=~metadata.creationTimestamp" in calls[1]
