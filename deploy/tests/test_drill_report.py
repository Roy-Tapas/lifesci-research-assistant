"""scripts/deploy/drill_report.py: the read-only report the restore drill runs inside the network."""

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "deploy"))
import drill_report as dr

URL = "postgresql://lifesci_api:S3cretPw@10.1.2.3:5432/lifesci?sslmode=require"


class Cursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...]:
        return self.rows[0]


class FakeConn:
    """Answers by a word in the query; a word in `fail` raises, like a missing privilege."""

    def __init__(
        self, fail: tuple[str, ...] = (), runs: int = 5, no_migration_right: bool = False
    ) -> None:
        self.fail, self.runs, self.closed, self.rolled_back = fail, runs, False, 0
        self.no_migration_right = no_migration_right
        self.read_migrations = False
        self.read_only = True

    def execute(self, query: Any, params: Any = None) -> Cursor:
        text = query if isinstance(query, str) else query.as_string()
        for word in self.fail:
            if word in text:
                raise RuntimeError("password=S3cretPw leaked in a message")
        if "has_table_privilege" in text and "schema_migrations" in text:
            return Cursor([(not self.no_migration_right,)])
        if "pg_extension" in text:
            return Cursor([("plpgsql", "1.0"), ("vector", "0.8.0")])
        if "schema_migrations" in text:
            self.read_migrations = True
            return Cursor([(9, "009_app_roles.sql")])
        if "information_schema" in text:
            return Cursor([("app", "runs"), ("knowledge", "passages")])
        if "knowledge.passages" in text and "md5" in text:
            return Cursor([(50, 794, "abc123")])
        return Cursor([(self.runs,)])

    def rollback(self) -> None:
        self.rolled_back += 1

    def close(self) -> None:
        self.closed = True


def test_swap_host_changes_only_the_host_and_rejects_names():
    swapped = dr.swap_host(URL, "10.9.9.9")
    assert "10.9.9.9" in swapped and "lifesci_api" in swapped
    for bad in ("evil.example.com", "10.1.1.1; drop", ""):
        with pytest.raises(ValueError):
            dr.swap_host(URL, bad)


def test_safe_blocks_anything_that_is_not_a_plain_word():
    assert dr.safe("app.runs") == "app.runs"
    assert dr.safe("a b") == "unprintable"
    assert dr.safe("postgresql://u:p@h/db") == "unprintable"


def test_line_has_the_prefix_and_safe_parts():
    assert dr.line("tbl", "live", "app.runs", 3) == "DRILLREPORT tbl live app.runs 3"


def test_report_prints_counts_names_and_fingerprint_only():
    lines = dr.report(FakeConn(), "live")
    assert "DRILLREPORT ext live vector 0.8.0" in lines
    assert "DRILLREPORT mig live 009_app_roles.sql 9" in lines
    assert "DRILLREPORT tbl live app.runs 5" in lines
    assert "DRILLREPORT tbl live knowledge.passages 5" in lines
    assert "DRILLREPORT fp live 50 794 abc123" in lines


def test_a_failing_query_becomes_an_error_line_with_the_class_name_only():
    conn = FakeConn(fail=("schema_migrations",))
    lines = dr.report(conn, "drill")
    assert "DRILLREPORT err drill migrations RuntimeError" in lines
    assert not any("S3cretPw" in x for x in lines)
    assert conn.rolled_back == 1
    assert any(
        x.startswith("DRILLREPORT fp drill") for x in lines
    )  # the rest still runs


def test_main_reports_both_sides_and_closes_both_connections():
    made: list[tuple[str, FakeConn]] = []

    def connect(url: str) -> FakeConn:
        conn = FakeConn(runs=7 if "10.9.9.9" in url else 9)
        made.append((url, conn))
        return conn

    out: list[str] = []
    code = dr.main({"DATABASE_URL": URL, "DRILL_HOST": "10.9.9.9"}, out.append, connect)
    assert code == 0 and out[-1] == "DRILLREPORT done"
    assert (
        "DRILLREPORT tbl live app.runs 9" in out
        and "DRILLREPORT tbl drill app.runs 7" in out
    )
    assert all(c.closed for _, c in made) and len(made) == 2
    assert "S3cretPw" not in "\n".join(out)


def test_main_connection_failure_prints_the_class_name_not_the_message():
    def connect(url: str) -> FakeConn:
        raise OSError(f"cannot reach {url}")

    out: list[str] = []
    code = dr.main({"DATABASE_URL": URL, "DRILL_HOST": "10.9.9.9"}, out.append, connect)
    assert code == 1
    assert (
        "DRILLREPORT err live connect OSError" in out
        and "DRILLREPORT err drill connect OSError" in out
    )
    assert "S3cretPw" not in "\n".join(out)


def test_main_needs_both_settings_and_a_private_address():
    out: list[str] = []
    assert dr.main({"DATABASE_URL": URL}, out.append) == 2
    assert (
        dr.main({"DATABASE_URL": URL, "DRILL_HOST": "db.example.com"}, out.append) == 2
    )
    assert all("S3cretPw" not in x for x in out)


def test_a_login_without_the_right_to_read_migrations_is_skipped_not_an_error():
    # The app's database login may not read public.schema_migrations. The report asks first, never
    # tries the read, prints "skip" (the script says "not checked") and carries on with the rest.
    conn = FakeConn(no_migration_right=True)
    lines = dr.report(conn, "live")
    assert "DRILLREPORT skip live migrations" in lines
    assert not any(" err " in x for x in lines) and not conn.read_migrations
    assert any(x.startswith("DRILLREPORT tbl live ") for x in lines)
    assert any(x.startswith("DRILLREPORT fp live ") for x in lines)
    assert conn.rolled_back == 0


def test_a_login_with_the_right_still_reports_the_migration():
    conn = FakeConn()
    assert "DRILLREPORT mig live 009_app_roles.sql 9" in dr.report(conn, "live")
