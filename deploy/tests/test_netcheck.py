"""scripts/deploy/network-check.ps1 and netcheck_report.py, against fakes.

The script runs start to finish under Windows PowerShell 5.1 with fake gcloud (same machinery as
test_ps_scripts.py). Nothing here touches Google Cloud or a database.
"""

import re
import sys
from pathlib import Path
from typing import Any, Self

import pytest
from ps_harness import PS51, Sandbox

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "deploy"))
import netcheck_report as nr

SCRIPT = "network-check.ps1"
JOB = "lifesci-netcheck"
FULL_HASH = "3f9a1c" + "0d" * 29  # what must never be printed in full


# ------------------------------------------------------------------ the job's own code
class Cursor:
    def __init__(self, rows: list[tuple[Any, ...]], seen: list[str]) -> None:
        self.rows, self.seen = rows, seen

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: str) -> None:
        self.seen.append(query)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


class Conn:
    def __init__(
        self, rows: list[tuple[Any, ...]], seen: list[str], boom: Exception | None
    ) -> None:
        self.rows, self.seen, self.boom = rows, seen, boom
        self.read_only = False
        self.read_only_at_query: list[bool] = []

    def __enter__(self) -> Self:
        if self.boom:
            raise self.boom
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self) -> Cursor:
        outer = self

        class Cur(Cursor):
            def execute(self, query: str) -> None:
                outer.read_only_at_query.append(outer.read_only)
                super().execute(query)

        return Cur(self.rows, self.seen)


def run_report(rows: list[tuple[Any, ...]], boom: Exception | None = None):
    seen: list[str] = []
    conns: list[Conn] = []
    urls: list[str] = []

    def connect(url: str) -> Conn:
        urls.append(url)
        conns.append(Conn(rows, seen, boom))
        return conns[-1]

    lines: list[str] = []
    code = nr.run("postgresql://u:SECRETPW@10.1.2.3/db", connect, lines.append)
    return code, lines, seen, conns


def test_report_prints_six_characters_and_a_count_and_ends_with_done():
    code, lines, seen, _ = run_report([("3f9a1c", 2), ("b07e22", 1)])
    assert code == 0
    assert lines == [
        "NETCHECK net 3f9a1c 2",
        "NETCHECK net b07e22 1",
        "NETCHECK rows 2",
        "NETCHECK done",
    ]
    assert (
        len(seen) == 1
        and "left(network_hash, 6)" in seen[0]
        and "GROUP BY 1" in seen[0]
    )


def test_report_session_is_read_only_before_the_query_and_the_query_only_reads():
    _, _, seen, conns = run_report([("3f9a1c", 1)])
    assert conns[0].read_only_at_query == [True]
    assert re.match(r"^\s*SELECT\b", seen[0]) and not re.search(
        r"\b(INSERT|UPDATE|DELETE|DROP|ALTER)\b", seen[0], re.IGNORECASE
    )


def test_report_never_prints_more_than_six_characters_of_a_hash():
    # even if the query handed back a longer value, only a valid 6-hex prefix is shown
    _, lines, _, _ = run_report([(FULL_HASH, 1), ("zz", 3)])
    assert lines[:2] == ["NETCHECK net unprintable 1", "NETCHECK net unprintable 3"]
    assert FULL_HASH not in "\n".join(lines)


def test_report_with_no_rows_still_finishes():
    code, lines, _, _ = run_report([])
    assert code == 0 and lines == ["NETCHECK rows 0", "NETCHECK done"]


def test_report_error_shows_only_the_class_name_never_the_message():
    boom = RuntimeError("could not connect to 10.1.2.3 as u password SECRETPW")
    code, lines, _, _ = run_report([], boom)
    assert code == 1 and lines == ["NETCHECK err RuntimeError", "NETCHECK done"]
    assert "SECRETPW" not in "\n".join(lines) and "10.1.2.3" not in "\n".join(lines)


def test_error_line_hides_an_odd_class_name():
    odd = type("Odd-Name With Spaces", (Exception,), {})
    assert nr.error_line(odd("x")) == "NETCHECK err Error"


def test_main_without_a_database_url_fails_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert nr.main([]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "NETCHECK err MissingDatabaseUrl",
        "NETCHECK done",
    ]


# ------------------------------------------------------------------ the PowerShell script
pytestmark_ps = pytest.mark.skipif(
    not PS51.exists(), reason="needs Windows PowerShell 5.1"
)


def ready(sb: Sandbox) -> None:
    sb.pin_images()
    sb.google.add_versions("api-database-url", ["ENABLED"])


def job_exists(sb: Sandbox) -> bool:
    return JOB in sb.state().get("drill", {}).get("jobs", [])


def gcloud_calls(sb: Sandbox, *words: str) -> list[list[str]]:
    return [
        c["argv"]
        for c in sb.calls()
        if c["tool"] == "gcloud" and all(w in c["argv"] for w in words)
    ]


@pytestmark_ps
def test_a_wrong_word_creates_nothing(sb):
    ready(sb)
    r = sb.run(SCRIPT, answers=["yes"])
    assert "Cancelled. Nothing was changed." in r.out
    assert not gcloud_calls(sb, "jobs", "deploy") and not job_exists(sb)


@pytestmark_ps
def test_no_pinned_image_stops_before_any_job_call(sb):
    sb.google.add_versions("api-database-url", ["ENABLED"])
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 1 and "no pinned api image" in r.out
    assert not gcloud_calls(sb, "jobs", "deploy")


@pytestmark_ps
def test_secret_without_a_value_stops_before_any_job_call(sb):
    sb.pin_images()
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 1 and "api-database-url" in r.out
    assert not gcloud_calls(sb, "jobs", "deploy")


@pytestmark_ps
def test_happy_path_builds_the_job_as_documented_prints_prefixes_and_deletes_it(sb):
    ready(sb)
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 0, r.text
    deploy = gcloud_calls(sb, "jobs", "deploy", JOB)
    assert len(deploy) == 1
    argv = deploy[0]
    image = argv[argv.index("--image") + 1]
    assert re.search(r"/api@sha256:[0-9a-f]{64}$", image)
    assert (
        argv[argv.index("--service-account") + 1]
        == "lifesci-ops@your-gcp-project-id.iam.gserviceaccount.com"
    )
    assert (
        argv[argv.index("--set-secrets") + 1] == "DATABASE_URL=api-database-url:latest"
    )
    assert (
        "--set-env-vars" not in argv
    )  # no value of any kind is passed on the command line
    assert argv[argv.index("--max-retries") + 1] == "0"
    assert gcloud_calls(sb, "jobs", "execute", JOB, "--wait")
    assert "network 3f9a1c  :  1" in r.out and "network b07e22  :  1" in r.out
    assert "Container called exit" not in r.out  # log noise is filtered out
    assert gcloud_calls(sb, "jobs", "delete", JOB, "--quiet")
    assert not job_exists(sb) and f"{JOB} is gone" in r.out


@pytestmark_ps
def test_one_row_with_two_questions_is_flagged(sb):
    ready(sb)
    sb.add_scenario(netcheck_lines=["NETCHECK net 3f9a1c 2", "NETCHECK rows 1"])
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 0 and "everyone is counted as one network" in r.out
    assert not job_exists(sb)


@pytestmark_ps
def test_only_well_formed_lines_are_ever_shown(sb):
    ready(sb)
    sb.add_scenario(
        netcheck_lines=[
            f"NETCHECK net {FULL_HASH} 1",
            "NETCHECK net 3f9a1c 1 extra words",
            "NETCHECK net zzzzzz 4",
            "NETCHECK net b07e22 1",
        ]
    )
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 0
    assert (
        FULL_HASH not in r.text
        and "extra words" not in r.text
        and "zzzzzz" not in r.text
    )
    assert "network b07e22  :  1" in r.out and "3f9a1c" not in r.out


@pytestmark_ps
def test_job_failure_still_deletes_the_job_and_shows_the_error_class_only(sb):
    ready(sb)
    sb.add_scenario(
        job_exit={"netcheck": 1}, netcheck_lines=["NETCHECK err OperationalError"]
    )
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 1 and "OperationalError" in r.out
    assert gcloud_calls(sb, "jobs", "delete", JOB) and not job_exists(sb)


@pytestmark_ps
def test_a_failed_creation_still_runs_the_delete(sb):
    ready(sb)
    sb.add_scenario(netcheck_fail="deploy")
    r = sb.run(SCRIPT, answers=["NETCHECK"])
    assert r.rc == 1 and "creating lifesci-netcheck failed" in r.out
    assert not gcloud_calls(sb, "jobs", "execute")
    assert gcloud_calls(sb, "jobs", "delete", JOB)


@pytestmark_ps
def test_a_report_that_never_appears_still_deletes_the_job(sb):
    ready(sb)
    sb.add_scenario(no_logs=True)
    r = sb.run(SCRIPT, answers=["NETCHECK"], timeout=400)
    assert r.rc == 1 and "did not appear in Cloud Logging" in r.out
    assert gcloud_calls(sb, "jobs", "delete", JOB) and not job_exists(sb)


def test_the_script_text_keeps_its_promises():
    text = (
        Path(__file__).resolve().parents[2] / "scripts/deploy/network-check.ps1"
    ).read_text()
    assert "Confirm-Typed 'NETCHECK'" in text
    assert text.index("Confirm-Typed 'NETCHECK'") < text.index("'jobs', 'deploy'")
    assert "finally {" in text and "'jobs', 'delete'" in text
    assert "--set-env-vars" not in text and "api-database-url:latest" in text
