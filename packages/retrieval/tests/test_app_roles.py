"""The API and ingestion database roles (migration 009) can do their work and nothing more.
Database tests use a throwaway database and act as each role with SET ROLE (no password)."""

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors, sql
from psycopg.conninfo import make_conninfo
from retrieval import migrate as m

ROLES = ("lifesci_api", "lifesci_ingest")


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    name = f"roles_test_{uuid.uuid4().hex[:12]}"
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    connection = psycopg.connect(make_conninfo(url, dbname=name))
    try:
        m.migrate(connection, m.load_migrations())
        connection.execute(
            "INSERT INTO knowledge.documents (document_id, version, title, license, source_url,"
            " raw_uri, checksum, pipeline_ver) VALUES ('PMC1', 'v1', 't', 'cc-by', 'u', 'r', 'c', 'p')"
        )
        connection.execute(
            "INSERT INTO knowledge.passages (document_id, section, ordinal, text, token_count,"
            " chunk_ver) VALUES ('PMC1', 'results', 0, 'semaglutide', 3, 'c1')"
        )
        connection.commit()
        connection.autocommit = (
            True  # SET ROLE then lasts, and a refusal ends only its statement
        )
        yield connection
    finally:
        connection.close()
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.close()


def act_as(conn: psycopg.Connection, role: str) -> None:
    conn.execute("RESET ROLE")
    row = conn.execute(
        "SELECT rolsuper OR pg_has_role(%s, 'MEMBER') FROM pg_roles"
        " WHERE rolname = current_user",
        (role,),
    ).fetchone()
    if not row or not row[0]:
        pytest.skip(f"test user cannot SET ROLE {role}")
    conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))


def refused(conn: psycopg.Connection, statement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement.encode())  # type: ignore[call-overload]


@pytest.mark.parametrize("role", ROLES)
def test_roles_are_plain_logins(conn: psycopg.Connection, role: str) -> None:
    row = conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, rolreplication, rolbypassrls"
        " FROM pg_roles WHERE rolname = %s",
        (role,),
    ).fetchone()
    assert row == (False, False, False, True, False, False)
    members = conn.execute(
        "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
        " WHERE r.rolname = %s",
        (role,),
    ).fetchone()
    assert members == (
        0,
    )  # no membership in cloudsqlsuperuser, pg_write_all_data or any role


@pytest.mark.parametrize("role", ROLES)
def test_roles_own_nothing_and_have_no_ddl_privilege_anywhere(
    conn: psycopg.Connection, role: str
) -> None:
    owned = conn.execute(
        "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner"
        " WHERE r.rolname = %s",
        (role,),
    ).fetchone()
    assert owned == (0,)
    for schema in ("public", "app", "knowledge"):
        row = conn.execute(
            "SELECT has_schema_privilege(%s, %s, 'CREATE')", (role, schema)
        ).fetchone()
        assert row == (False,), schema
    tables = conn.execute(
        "SELECT schemaname || '.' || tablename FROM pg_tables"
        " WHERE schemaname IN ('app', 'knowledge')"
    ).fetchall()
    assert len(tables) > 10
    for (table,) in tables:
        for privilege in ("TRUNCATE", "REFERENCES", "TRIGGER"):
            row = conn.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (role, table, privilege)
            ).fetchone()
            assert row == (False,), (table, privilege)


def test_migration_can_run_twice_on_one_server(conn: psycopg.Connection) -> None:
    body = next(x for x in m.load_migrations() if x.name == "009_app_roles.sql").sql
    conn.execute(body.encode())  # type: ignore[call-overload]


# ----------------------------------------------------------------------------- the API role

NEW_DOCUMENT = (
    "INSERT INTO knowledge.documents (document_id, version, title, license, source_url, raw_uri,"
    " checksum, pipeline_ver) VALUES ('PMC2', 'v1', 't', 'cc-by', 'u', 'r', 'c', 'p')"
)
NEW_PASSAGE = (
    "INSERT INTO knowledge.passages (document_id, section, ordinal, text, token_count, chunk_ver)"
    " VALUES ('PMC2', 'results', 0, 'tirzepatide', 3, 'c1')"
)

API_ALLOWED = [
    "SELECT count(*) FROM knowledge.passages",
    "SELECT count(*) FROM knowledge.documents d JOIN knowledge.passages p USING (document_id)",
    "SELECT count(*) FROM knowledge.synonyms",
    "SELECT count(*) FROM app.runs",
    "INSERT INTO app.audit (event_type) VALUES ('test')",
    "SELECT count(*) FROM app.audit",
    "UPDATE app.controls SET kill_switch = kill_switch",
    "DELETE FROM app.messages",
    "SELECT nextval(pg_get_serial_sequence('app.messages', 'message_id'))",
]

API_REFUSED = [
    # it cannot edit papers, passages or synonyms
    NEW_DOCUMENT,
    "UPDATE knowledge.passages SET text = 'edited'",
    "UPDATE knowledge.documents SET title = 'edited'",
    "DELETE FROM knowledge.passages",
    "DELETE FROM knowledge.documents",
    "INSERT INTO knowledge.synonyms (term, canonical, source) VALUES ('a', 'b', 'manual')",
    "TRUNCATE knowledge.passages",
    # the audit trail is append-only
    "UPDATE app.audit SET event_type = 'edited'",
    "DELETE FROM app.audit",
    "TRUNCATE app.audit",
    # no schema change of any kind
    "CREATE TABLE app.extra (id int)",
    "CREATE TABLE public.extra (id int)",
    "CREATE TABLE knowledge.extra (id int)",
    "CREATE SCHEMA extra",
    "DROP TABLE app.runs",
    "DROP TABLE knowledge.passages",
    "DROP SCHEMA app CASCADE",
    "ALTER TABLE app.runs ADD COLUMN extra int",
    "ALTER TABLE app.controls DROP COLUMN kill_switch",
    "TRUNCATE app.runs",
    "CREATE INDEX extra_idx ON app.runs (created_at)",
    "DROP INDEX knowledge.passages_pkey",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE ROLE sneaky LOGIN",
    "ALTER ROLE lifesci_api SUPERUSER",
    "COPY app.runs TO PROGRAM 'true'",
]


def test_the_api_role_cannot_grant_itself_more(conn: psycopg.Connection) -> None:
    act_as(conn, "lifesci_api")
    conn.execute(
        b"GRANT ALL ON ALL TABLES IN SCHEMA knowledge TO lifesci_api"
    )  # a warning only
    refused(conn, "UPDATE knowledge.passages SET text = 'edited'")
    refused(conn, "DELETE FROM knowledge.documents")


def test_the_api_role_can_do_its_work(conn: psycopg.Connection) -> None:
    act_as(conn, "lifesci_api")
    for statement in API_ALLOWED:
        conn.execute(statement.encode())  # type: ignore[call-overload]


@pytest.mark.parametrize("statement", API_REFUSED)
def test_the_api_role_is_refused(conn: psycopg.Connection, statement: str) -> None:
    act_as(conn, "lifesci_api")
    refused(conn, statement)


# ------------------------------------------------------------------- the ingestion role

INGEST_ALLOWED = [
    NEW_DOCUMENT,
    NEW_PASSAGE,
    "UPDATE knowledge.passages SET text = 'tirzepatide' WHERE document_id = 'PMC2'",
    "INSERT INTO knowledge.synonyms (term, canonical, source) VALUES ('a', 'b', 'manual')",
    "DELETE FROM knowledge.synonyms WHERE source = 'manual'",
    "DELETE FROM knowledge.documents WHERE document_id = 'PMC2'",
    "SELECT count(*) FROM knowledge.passages",
]

INGEST_REFUSED = [
    # nothing in app
    "SELECT count(*) FROM app.runs",
    "SELECT count(*) FROM app.audit",
    "INSERT INTO app.audit (event_type) VALUES ('test')",
    "UPDATE app.controls SET kill_switch = true",
    "DELETE FROM app.messages",
    "SELECT nextval(pg_get_serial_sequence('app.messages', 'message_id'))",
    # no schema change
    "CREATE TABLE knowledge.extra (id int)",
    "CREATE TABLE public.extra (id int)",
    "CREATE SCHEMA extra",
    "DROP TABLE knowledge.passages",
    "ALTER TABLE knowledge.passages ADD COLUMN extra int",
    "TRUNCATE knowledge.passages",
    "CREATE INDEX extra_idx ON knowledge.passages (ordinal)",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE ROLE sneaky LOGIN",
    "COPY knowledge.passages TO PROGRAM 'true'",
]


def test_the_ingestion_role_can_do_its_work(conn: psycopg.Connection) -> None:
    act_as(conn, "lifesci_ingest")
    for statement in INGEST_ALLOWED:
        conn.execute(statement.encode())  # type: ignore[call-overload]


@pytest.mark.parametrize("statement", INGEST_REFUSED)
def test_the_ingestion_role_is_refused(
    conn: psycopg.Connection, statement: str
) -> None:
    act_as(conn, "lifesci_ingest")
    refused(conn, statement)


def test_a_table_added_by_a_later_migration_follows_the_same_rules(
    conn: psycopg.Connection,
) -> None:
    conn.execute("RESET ROLE")
    conn.execute("CREATE TABLE app.later (id int)")
    conn.execute("CREATE TABLE knowledge.later (id int)")
    act_as(conn, "lifesci_api")
    conn.execute("INSERT INTO app.later VALUES (1)")
    conn.execute("SELECT * FROM knowledge.later")
    refused(conn, "INSERT INTO knowledge.later VALUES (1)")
    act_as(conn, "lifesci_ingest")
    conn.execute("INSERT INTO knowledge.later VALUES (1)")
    refused(conn, "SELECT * FROM app.later")
