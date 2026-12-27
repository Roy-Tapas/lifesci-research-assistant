"""Operator commands (ADR 0019), run on the laptop against the local database for now:

    uv run python -m api.admin link create --label "Acme Bio"
    uv run python -m api.admin link renew  --label "Acme Bio" [--days 14] [--daily-limit 10]
    uv run python -m api.admin link revoke --label "Acme Bio"
    uv run python -m api.admin link report [--label "Acme Bio"]
    uv run python -m api.admin setting public_visitor_limit 5
    uv run python -m api.admin kill-switch on|off
    uv run python -m api.admin stats        (passages, fingerprint, runs, kill switch: no content)

`link create` prints the link once and stores only the SHA-256 of its secret. Nothing here prints
a password or a stored secret; output holds labels and counts only. Every command writes an audit
row (event type admin_*, details: labels, setting names and values).
In the cloud they run as a Cloud Run Job: `--remote` before the command starts it (api.remote).
"""

import argparse
import asyncio
import hashlib
import os
import re
import secrets
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

import psycopg
from dotenv import load_dotenv
from psycopg.conninfo import conninfo_to_dict
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from api.adapters.postgres import PgStore

DEFAULT_DAYS = 14
DEFAULT_LINK_LIMIT = 10
DEFAULT_BASE_URL = "http://127.0.0.1:7860"
INT_SETTINGS = (
    "public_visitor_limit",
    "public_network_limit",
    "public_daily_limit",
    "links_daily_limit",
    "max_inflight_runs",
    "max_inflight_public",
    "refund_blocked_max",
    "abandon_after_seconds",
    "retention_days",
    "network_hash_days",
)
USD_SETTINGS = ("public_cap_usd", "links_cap_usd", "run_reserve_usd")
TODAY = "(now() AT TIME ZONE 'utc')::date"


class AdminError(Exception):
    """A command that cannot be done. The message is safe to print."""


@dataclass(frozen=True)
class NewLink:
    link_id: uuid.UUID
    label: str
    expires_at: datetime
    url: str


@dataclass(frozen=True)
class LinkRow:
    label: str
    status: str  # active, expired or revoked
    expires_at: datetime
    daily_limit: int
    questions_today: int
    cost_today: Decimal
    questions_total: int
    cost_total: Decimal


def audit(conn: psycopg.Connection, event: str, detail: dict[str, object]) -> None:
    conn.execute(
        "INSERT INTO app.audit (user_id, event_type, detail) VALUES (NULL, %s, %s)",
        (event, Jsonb(detail)),
    )


def _link_by_label(conn: psycopg.Connection, label: str) -> tuple[uuid.UUID, bool]:
    row = conn.execute(
        "SELECT link_id, revoked FROM app.access_links WHERE label = %s", (label,)
    ).fetchone()
    if row is None:
        raise AdminError(f"no link with the label {label!r}")
    return row[0], row[1]


def create_link(
    conn: psycopg.Connection,
    label: str,
    *,
    days: int = DEFAULT_DAYS,
    daily_limit: int = DEFAULT_LINK_LIMIT,
    base_url: str = DEFAULT_BASE_URL,
    link_id: uuid.UUID | None = None,
    secret_sha256: str | None = None,
) -> NewLink:
    """Make a link. Only the hash of the secret is stored; the returned URL is shown once.

    With `link_id` and `secret_sha256` (the cloud job, ADR 0019) the secret was made on the
    laptop and only its hash arrives here, so the URL returned is without a secret."""
    label = label.strip()
    if not 1 <= len(label) <= 100:
        raise AdminError("the label must be 1 to 100 characters")
    if days < 1 or daily_limit < 0:
        raise AdminError("days must be at least 1 and the daily limit at least 0")
    if (link_id is None) != (secret_sha256 is None):
        raise AdminError("give both the link id and the secret hash, or neither")
    if secret_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", secret_sha256):
        raise AdminError("the secret hash must be 64 hex characters")
    link_id = link_id or uuid.uuid4()
    secret = "" if secret_sha256 else secrets.token_urlsafe(32)
    digest = secret_sha256 or hashlib.sha256(secret.encode()).hexdigest()
    try:
        row = conn.execute(
            "INSERT INTO app.access_links (link_id, label, secret_sha256, daily_limit, expires_at)"
            " VALUES (%s, %s, %s, %s, now() + make_interval(days => %s)) RETURNING expires_at",
            (
                link_id,
                label,
                digest,
                daily_limit,
                days,
            ),
        ).fetchone()
    except UniqueViolation:
        conn.rollback()
        raise AdminError(
            f"a link labelled {label!r} already exists; renew or revoke it"
        ) from None
    assert row is not None
    audit(conn, "admin_link_create", {"label": label, "link_id": str(link_id)})
    conn.commit()
    url = f"{base_url.rstrip('/')}/#k={link_id}.{secret}" if secret else ""
    return NewLink(link_id, label, row[0], url)


def renew_link(
    conn: psycopg.Connection,
    label: str,
    *,
    days: int = DEFAULT_DAYS,
    daily_limit: int | None = None,
) -> datetime:
    """Set the expiry to `days` from now. A revoked link stays revoked: make a new one."""
    link_id, revoked = _link_by_label(conn, label)
    if revoked:
        raise AdminError(f"the link {label!r} is revoked; create a new link instead")
    if days < 1:
        raise AdminError("days must be at least 1")
    row = conn.execute(
        "UPDATE app.access_links SET expires_at = now() + make_interval(days => %s),"
        " daily_limit = coalesce(%s, daily_limit) WHERE link_id = %s RETURNING expires_at",
        (days, daily_limit, link_id),
    ).fetchone()
    assert row is not None
    audit(conn, "admin_link_renew", {"label": label, "days": days})
    conn.commit()
    expires: datetime = row[0]
    return expires


def revoke_link(conn: psycopg.Connection, label: str) -> None:
    link_id, _ = _link_by_label(conn, label)
    conn.execute(
        "UPDATE app.access_links SET revoked = true WHERE link_id = %s", (link_id,)
    )
    audit(conn, "admin_link_revoke", {"label": label})
    conn.commit()


def report_links(conn: psycopg.Connection, label: str | None = None) -> list[LinkRow]:
    """Questions (refunded ones excluded) and recorded cost per link, today (UTC) and in total."""
    rows = conn.execute(
        f"SELECT l.label,"
        f" CASE WHEN l.revoked THEN 'revoked' WHEN l.expires_at <= now() THEN 'expired'"
        f"      ELSE 'active' END,"
        f" l.expires_at, l.daily_limit,"
        f" count(r.run_id) FILTER (WHERE r.refund_kind IS NULL AND r.quota_day = {TODAY}),"
        f" coalesce(sum(r.est_cost_usd) FILTER (WHERE r.quota_day = {TODAY}), 0),"
        f" count(r.run_id) FILTER (WHERE r.refund_kind IS NULL),"
        f" coalesce(sum(r.est_cost_usd), 0)"
        f" FROM app.access_links l LEFT JOIN app.runs r ON r.link_id = l.link_id"
        f" WHERE (%s::text IS NULL OR l.label = %s) GROUP BY l.link_id ORDER BY l.label",  # type: ignore[arg-type]
        (label, label),
    ).fetchall()
    audit(conn, "admin_link_report", {"label": label})
    conn.commit()
    return [LinkRow(*row) for row in rows]


def set_setting(conn: psycopg.Connection, name: str, raw: str) -> None:
    """Change one setting of app.controls. The name is checked against a fixed list."""
    value: int | Decimal
    try:
        if name in INT_SETTINGS:
            value = int(raw)
        elif name in USD_SETTINGS:
            value = Decimal(raw)
        else:
            raise AdminError(
                "unknown setting; choose one of: "
                + ", ".join(INT_SETTINGS + USD_SETTINGS)
            )
    except (ValueError, InvalidOperation):
        raise AdminError(f"{name} needs a number") from None
    try:
        conn.execute(f"UPDATE app.controls SET {name} = %s", (value,))  # type: ignore[arg-type]
    except CheckViolation:
        conn.rollback()
        raise AdminError(f"{value} is not allowed for {name}") from None
    audit(conn, "admin_setting", {"name": name, "value": str(value)})
    conn.commit()


def set_kill_switch(conn: psycopg.Connection, on: bool) -> None:
    conn.execute("UPDATE app.controls SET kill_switch = %s", (on,))
    audit(conn, "admin_kill_switch", {"on": on})
    conn.commit()


@dataclass(frozen=True)
class Stats:
    documents: int
    passages: int
    runs_today: int
    kill_switch: bool
    passage_fingerprint: (
        str  # md5 over every passage's id, section, order and text hash
    )


def collect_stats(conn: psycopg.Connection) -> Stats:
    """Counts only: the size of the corpus, today's runs and the kill switch."""
    row = conn.execute(
        f"SELECT (SELECT count(*) FROM knowledge.documents),"
        f" (SELECT count(*) FROM knowledge.passages),"
        f" (SELECT count(*) FROM app.runs WHERE quota_day = {TODAY}),"
        f" (SELECT kill_switch FROM app.controls),"
        f" (SELECT coalesce(md5(string_agg(document_id || '|' || section || '|' || ordinal"
        f" || '|' || md5(text), ',' ORDER BY document_id, section, ordinal)), 'empty')"
        f" FROM knowledge.passages)"
    ).fetchone()
    assert row is not None
    audit(conn, "admin_stats", {})
    conn.commit()
    return Stats(*row)


def format_report(rows: Sequence[LinkRow]) -> str:
    if not rows:
        return "no links"
    header = (
        f"{'label':<24}{'status':<9}{'expires (UTC)':<18}{'limit':>6}"
        f"{'today':>7}{'today $':>10}{'total':>7}{'total $':>10}"
    )
    lines = [header]
    for r in rows:
        lines.append(
            f"{r.label[:23]:<24}{r.status:<9}{r.expires_at:%Y-%m-%d %H:%M}  {r.daily_limit:>6}"
            f"{r.questions_today:>7}{r.cost_today:>10.4f}{r.questions_total:>7}"
            f"{r.cost_total:>10.4f}"
        )
    return "\n".join(lines)


def run_maintenance(job: str) -> str:
    """The sweep of abandoned runs, or the retention purge, against the connected database."""
    url = os.environ["DATABASE_URL"]

    async def go() -> str:
        async with AsyncConnectionPool(url, open=False, min_size=1, max_size=2) as pool:
            store = PgStore(pool)
            found = (
                await store.sweep_abandoned()
                if job == "sweep"
                else await store.purge_expired()
            )
        return f"{job}: {found.model_dump_json()}"

    if sys.platform == "win32":  # psycopg's async mode cannot use the Proactor loop
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            return runner.run(go())
    return asyncio.run(go())


def connect() -> psycopg.Connection:
    load_dotenv()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise AdminError("DATABASE_URL is not set; see .env.example")
    try:
        return psycopg.connect(url, connect_timeout=5)
    except psycopg.OperationalError:
        raise AdminError("cannot connect to the database; is it running?") from None


def where_connected(conn: psycopg.Connection) -> str:
    """Host, port and database name, never the user's password."""
    info = conninfo_to_dict(conn.info.dsn)
    return (
        f"{info.get('host', '?')}:{info.get('port', '5432')}/{info.get('dbname', '?')}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m api.admin")
    top = parser.add_subparsers(dest="group", required=True)
    link = top.add_parser("link").add_subparsers(dest="action", required=True)
    create = link.add_parser("create")
    create.add_argument("--label", required=True)
    create.add_argument("--days", type=int, default=DEFAULT_DAYS)
    create.add_argument("--daily-limit", type=int, default=DEFAULT_LINK_LIMIT)
    create.add_argument(
        "--base-url", default=os.environ.get("PUBLIC_UI_URL") or DEFAULT_BASE_URL
    )
    # Used by the cloud job: the laptop made the secret and sends only these two values.
    create.add_argument("--link-id", type=uuid.UUID)
    create.add_argument("--secret-sha256")
    renew = link.add_parser("renew")
    renew.add_argument("--label", required=True)
    renew.add_argument("--days", type=int, default=DEFAULT_DAYS)
    renew.add_argument("--daily-limit", type=int)
    link.add_parser("revoke").add_argument("--label", required=True)
    link.add_parser("report").add_argument("--label")
    setting = top.add_parser("setting")
    setting.add_argument("name")
    setting.add_argument("value")
    top.add_parser("kill-switch").add_argument("state", choices=("on", "off"))
    top.add_parser("stats")
    # Maintenance runs only when an operator runs it. Nothing starts it locally.
    top.add_parser("sweep")
    top.add_parser("retention")
    return parser


def run(
    args: argparse.Namespace, conn: psycopg.Connection, out: Callable[[str], None]
) -> None:
    if args.group == "link" and args.action == "create":
        made = create_link(
            conn, args.label, days=args.days, daily_limit=args.daily_limit,
            base_url=args.base_url, link_id=args.link_id, secret_sha256=args.secret_sha256,
        )  # fmt: skip
        out(
            f"Created link for {made.label!r}, valid until {made.expires_at:%Y-%m-%d %H:%M} UTC."
        )
        if made.url:
            out("Copy it now. It is shown only once and cannot be recovered:")
            out(made.url)
    elif args.group == "link" and args.action == "renew":
        until = renew_link(
            conn, args.label, days=args.days, daily_limit=args.daily_limit
        )
        out(f"Renewed {args.label!r} until {until:%Y-%m-%d %H:%M} UTC.")
    elif args.group == "link" and args.action == "revoke":
        revoke_link(conn, args.label)
        out(f"Revoked {args.label!r}. It stops working on the next question.")
    elif args.group == "link" and args.action == "report":
        out(format_report(report_links(conn, args.label)))
    elif args.group == "setting":
        set_setting(conn, args.name, args.value)
        out(f"{args.name} = {args.value}")
    elif args.group == "stats":
        st = collect_stats(conn)
        out(
            f"documents={st.documents} passages={st.passages} "
            f"runs_today={st.runs_today} kill_switch={'on' if st.kill_switch else 'off'} "
            f"fingerprint={st.passage_fingerprint}"
        )
    elif args.group in ("sweep", "retention"):
        out(run_maintenance(args.group))
    else:
        set_kill_switch(conn, args.state == "on")
        out(f"Kill switch {args.state}.")


def main(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    if given[:1] == [
        "--remote"
    ]:  # start the Cloud Run Job instead of using a local database
        from api.remote import main as remote_main

        load_dotenv()
        return remote_main(given[1:])
    args = build_parser().parse_args(given)
    try:
        with connect() as conn:
            out(f"[database {where_connected(conn)}]")
            run(args, conn, out)
    except AdminError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
