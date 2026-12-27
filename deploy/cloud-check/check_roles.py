"""Run inside the api container of the cloud check. The container's DATABASE_URL is the limited
lifesci_api role, as in the cloud. This script proves, against the real migrated database:

  * the api role does the work the api and the operator job do (the real `api.admin stats` and
    `sweep` commands run as that role) and is refused everything that edits papers or the schema;
  * the ingestion role writes knowledge and is refused app data and every schema change.

It prints a line per case and exits 1 if any case behaves differently. No password is printed."""

import os
import subprocess
import sys

import psycopg
from psycopg import errors

failures = 0


def report(label: str, ok: bool) -> None:
    global failures
    print(("   ok   " if ok else "   FAIL ") + label)
    failures += 0 if ok else 1


def allowed(conn: psycopg.Connection, who: str, statement: str) -> None:
    try:
        conn.execute(statement)  # type: ignore[arg-type]
        report(f"{who} may: {statement[:70]}", True)
    except psycopg.Error as exc:
        report(f"{who} may: {statement[:70]} ({type(exc).__name__})", False)


def refused(conn: psycopg.Connection, who: str, statement: str) -> None:
    try:
        conn.execute(statement)  # type: ignore[arg-type]
        report(f"{who} is refused: {statement[:60]} (it RAN)", False)
    except errors.InsufficientPrivilege:
        report(f"{who} is refused: {statement[:60]}", True)
    except psycopg.Error as exc:
        report(
            f"{who} is refused: {statement[:60]} (wrong error {type(exc).__name__})",
            False,
        )


def open_as(url: str) -> psycopg.Connection:
    return psycopg.connect(url, autocommit=True, connect_timeout=5)


api = open_as(os.environ["DATABASE_URL"])
who = api.execute("SELECT current_user").fetchone()
report("the api container connects as lifesci_api", who == ("lifesci_api",))
for statement in (
    "SELECT count(*) FROM knowledge.passages",
    "INSERT INTO app.audit (event_type) VALUES ('role_check')",
    "SELECT count(*) FROM app.runs",
    "UPDATE app.controls SET kill_switch = kill_switch",
):
    allowed(api, "api", statement)
for statement in (
    "UPDATE knowledge.passages SET text = 'x'",
    "DELETE FROM knowledge.documents",
    "TRUNCATE knowledge.passages",
    "UPDATE app.audit SET event_type = 'x'",
    "DELETE FROM app.audit",
    "CREATE TABLE app.sneaky (id int)",
    "CREATE TABLE public.sneaky (id int)",
    "DROP TABLE app.runs",
    "ALTER TABLE app.runs ADD COLUMN sneaky int",
    "CREATE ROLE sneaky LOGIN",
):
    refused(api, "api", statement)

ingest = open_as(os.environ["CHECK_INGEST_DATABASE_URL"])
who = ingest.execute("SELECT current_user").fetchone()
report("the ingestion job connects as lifesci_ingest", who == ("lifesci_ingest",))
allowed(ingest, "ingest", "SELECT count(*) FROM knowledge.passages")
allowed(ingest, "ingest", "DELETE FROM knowledge.synonyms WHERE source = 'manual'")
for statement in (
    "SELECT count(*) FROM app.runs",
    "UPDATE app.controls SET kill_switch = true",
    "CREATE TABLE knowledge.sneaky (id int)",
    "DROP TABLE knowledge.passages",
    "TRUNCATE knowledge.passages",
    "CREATE EXTENSION pg_trgm",
):
    refused(ingest, "ingest", statement)

# The real operator commands, run as the api role, exactly as the lifesci-admin job runs them.
for command in ("stats", "sweep", "retention"):
    done = subprocess.run(
        [sys.executable, "-m", "api.admin", command],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    report(f"api.admin {command} works as the api role", done.returncode == 0)
    if done.returncode != 0:
        print("   " + (done.stdout + done.stderr)[-300:].replace("\n", "\n   "))
sys.exit(1 if failures else 0)
