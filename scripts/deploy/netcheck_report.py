"""Today's questions per network, for scripts/deploy/network-check.ps1.

It runs as a temporary one-off Cloud Run job inside the private network (the script sends this
file as the job's argument). The runbook's check, in one read-only session:

    SELECT left(network_hash, 6), count(*) FROM app.runs WHERE created_at >= <today, UTC>
    AND network_hash IS NOT NULL GROUP BY 1

It prints only 6 characters of each hash and a count. It never prints a full hash, a row, a
question, a connection string or an error message (an error is reduced to its class name).

Environment: DATABASE_URL (from Secret Manager, the api login).
"""

import os
import re
import sys
from collections.abc import Callable, Sequence
from typing import Any

PREFIX = "NETCHECK"
HASH_PREFIX = re.compile(r"^[0-9a-f]{6}$")
ERROR_NAME = re.compile(r"^[A-Za-z0-9_]{1,60}$")
QUERY = (
    "SELECT left(network_hash, 6) AS network, count(*) AS questions FROM app.runs"
    " WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'utc') AT TIME ZONE 'utc'"
    " AND network_hash IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1"
)


def net_line(prefix: object, count: object) -> str:
    """One printable result line. Anything that is not 6 lowercase hex characters is hidden."""
    text = str(prefix)
    shown = text if HASH_PREFIX.match(text) else "unprintable"
    return f"{PREFIX} net {shown} {int(count)}"


def error_line(exc: BaseException) -> str:
    """The error's class name only: its message could hold an address or a user name."""
    name = type(exc).__name__
    return f"{PREFIX} err {name if ERROR_NAME.match(name) else 'Error'}"


def collect(connect: Callable[..., Any], url: str) -> list[tuple[str, int]]:
    """Run the count in a read-only session. `connect` is psycopg.connect (or a fake)."""
    with connect(url) as conn:
        conn.read_only = True  # the whole session is a read-only transaction
        with conn.cursor() as cur:
            cur.execute(QUERY)
            return [(str(p), int(n)) for p, n in cur.fetchall()]


def run(
    url: str, connect: Callable[..., Any], emit: Callable[[str], None] = print
) -> int:
    """Print the report lines. Returns the exit code: 0 on success, 1 on any failure."""
    code = 0
    try:
        rows = collect(connect, url)
        for prefix, count in rows:
            emit(net_line(prefix, count))
        emit(f"{PREFIX} rows {len(rows)}")
    except Exception as exc:  # noqa: BLE001 - reduced to the class name on purpose
        emit(error_line(exc))
        code = 1
    emit(f"{PREFIX} done")
    return code


def main(argv: Sequence[str] | None = None) -> int:
    del argv
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        print(f"{PREFIX} err MissingDatabaseUrl")
        print(f"{PREFIX} done")
        return 1
    import psycopg  # imported here so the tests need no database driver

    return run(url, psycopg.connect)


if __name__ == "__main__":
    sys.exit(main())
