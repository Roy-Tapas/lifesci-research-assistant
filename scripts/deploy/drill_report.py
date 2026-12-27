"""Read-only facts about two databases, for the restore drill (scripts/deploy/restore-drill.ps1).

It runs as a one-off Cloud Run job inside the private network (the script sends this file as the
job's argument). It prints COUNTS and NAMES only: extension names and versions, the newest
migration name, row counts per table, and the corpus fingerprint. It never prints a row, a
question, an answer, a password or a connection string.

Environment: DATABASE_URL (from Secret Manager, the live instance) and DRILL_HOST (the private
address of the temporary instance). Both connections are read-only.
"""

import contextlib
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

PREFIX = "DRILLREPORT"
SCHEMAS = ("knowledge", "app")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.]{1,80}$")
FINGERPRINT_SQL = (
    "SELECT (SELECT count(*) FROM knowledge.documents), count(*),"
    " coalesce(md5(string_agg(document_id || '|' || section || '|' || ordinal"
    " || '|' || md5(text), ',' ORDER BY document_id, section, ordinal)), 'empty')"
    " FROM knowledge.passages"
)


def swap_host(url: str, host: str) -> str:
    """The same connection with another host. Used only inside this process, never printed."""
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host):
        raise ValueError("DRILL_HOST must be a private IPv4 address")
    return make_conninfo(url, host=host, hostaddr=host)


def safe(value: object) -> str:
    """A value that is safe to print: letters, digits and . _ only, else a placeholder."""
    text = str(value)
    return text if SAFE_NAME.match(text) else "unprintable"


def line(*parts: object) -> str:
    return " ".join([PREFIX, *[safe(p) for p in parts]])


def report(conn: Any, side: str) -> list[str]:
    """The report lines for one database. A failing query becomes one ERR line (its class name)."""
    lines: list[str] = []

    def attempt(what: str, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - report the class name, never the message
            lines.append(line("err", side, what, type(exc).__name__))
            with contextlib.suppress(Exception):
                conn.rollback()

    def extensions() -> None:
        rows = conn.execute(
            "SELECT extname, extversion FROM pg_extension ORDER BY extname"
        ).fetchall()
        for name, version in rows:
            lines.append(line("ext", side, name, version))

    def migrations() -> None:
        # The app's database login may not read the migration table, and must not be given more
        # rights for this. Ask first; if it may not, say "skip" (the script prints "not checked").
        allowed = conn.execute(
            "SELECT has_table_privilege(current_user, 'public.schema_migrations', 'SELECT')"
        ).fetchone()[0]
        if not allowed:
            lines.append(line("skip", side, "migrations"))
            return
        row = conn.execute(
            "SELECT count(*), coalesce(max(name), 'none') FROM public.schema_migrations"
        ).fetchone()
        lines.append(line("mig", side, row[1], row[0]))

    def tables() -> None:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables"
            " WHERE table_type = 'BASE TABLE' AND table_schema = ANY(%s)"
            " AND has_table_privilege(quote_ident(table_schema) || '.' || quote_ident(table_name),"
            " 'SELECT') ORDER BY 1, 2",
            (list(SCHEMAS),),
        ).fetchall()
        for schema, name in rows:
            query = sql.SQL("SELECT count(*) FROM {}.{}").format(
                sql.Identifier(schema), sql.Identifier(name)
            )
            count = conn.execute(query).fetchone()[0]
            lines.append(line("tbl", side, f"{schema}.{name}", count))

    def fingerprint() -> None:
        docs, passages, digest = conn.execute(FINGERPRINT_SQL).fetchone()
        lines.append(line("fp", side, docs, passages, digest))

    attempt("extensions", extensions)
    attempt("migrations", migrations)
    attempt("tables", tables)
    attempt("fingerprint", fingerprint)
    return lines


def open_readonly(url: str) -> Any:
    conn = psycopg.connect(url, connect_timeout=10)
    conn.read_only = True
    return conn


def main(
    env: Mapping[str, str] | None = None,
    out: Callable[[str], None] = print,
    connect: Callable[[str], Any] = open_readonly,
) -> int:
    values = os.environ if env is None else env
    url = values.get("DATABASE_URL", "")
    host = values.get("DRILL_HOST", "")
    if not url or not host:
        out(line("err", "setup", "missing", "setting"))
        return 2
    try:
        targets = (("live", url), ("drill", swap_host(url, host)))
    except ValueError:
        out(line("err", "setup", "bad", "host"))
        return 2
    status = 0
    for side, target in targets:
        try:
            conn = connect(target)
        except Exception as exc:  # noqa: BLE001 - the class name only: a message can hold the URL
            out(line("err", side, "connect", type(exc).__name__))
            status = 1
            continue
        try:
            for text in report(conn, side):
                out(text)
        finally:
            conn.close()
    out(line("done"))
    return status


if __name__ == "__main__":
    sys.exit(main())
