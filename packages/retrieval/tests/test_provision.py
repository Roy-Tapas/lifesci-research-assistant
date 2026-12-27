"""Tests for retrieval.provision. The database test uses a throwaway role name."""

import uuid
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql
from retrieval import migrate as m
from retrieval import provision as p


def test_mcp_database_url_swaps_credentials_and_keeps_the_rest() -> None:
    url = p.mcp_database_url(
        "postgresql://owner:secret@localhost:5432/lifesci?sslmode=disable", "pw"
    )
    parts = urlsplit(url)
    assert (parts.username, parts.password) == ("lifesci_mcp", "pw")
    assert (parts.hostname, parts.port, parts.path, parts.query) == (
        "localhost",
        5432,
        "/lifesci",
        "sslmode=disable",
    )


def test_mcp_database_url_without_port_and_with_special_characters() -> None:
    url = p.mcp_database_url("postgresql://o:s@db/x", "a/b@c")
    parts = urlsplit(url)
    assert parts.port is None and parts.hostname == "db"
    assert parts.password == "a%2Fb%40c"


def test_append_env_adds_newline_and_keeps_existing_content(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"A=1")
    p.append_env(env, {"B": "2", "C": "3"})
    assert env.read_bytes() == b"A=1\nB=2\nC=3\n"


def test_append_env_creates_file_and_ignores_empty(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    p.append_env(env, {})
    assert not env.exists()
    p.append_env(env, {"A": "1"})
    assert env.read_text() == "A=1\n"


def test_provision_skips_everything_already_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_DATABASE_URL", "x")
    monkeypatch.setenv("MCP_TOKEN", "y")
    env = tmp_path / ".env"
    assert p.provision("postgresql://unused", env) == []
    assert not env.exists()


def test_provision_writes_token_without_touching_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MCP_DATABASE_URL", "x")
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    env = tmp_path / ".env"
    assert p.provision("postgresql://unused", env) == ["MCP_TOKEN"]
    key, _, value = env.read_text().strip().partition("=")
    assert key == "MCP_TOKEN" and len(value) == 48


def test_set_role_password_allows_login() -> None:
    try:
        url = m.database_url()
        admin = psycopg.connect(url, connect_timeout=3)
    except (RuntimeError, psycopg.OperationalError) as exc:
        pytest.skip(f"local database not reachable: {type(exc).__name__}")
    role = f"prov_test_{uuid.uuid4().hex[:8]}"
    admin.autocommit = True
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    try:
        p.set_role_password(admin, "it's-a-pw", role)
        row = admin.execute(
            "SELECT rolpassword IS NOT NULL FROM pg_authid WHERE rolname = %s", (role,)
        ).fetchone()
        assert row == (True,)
    except psycopg.errors.InsufficientPrivilege:
        pytest.skip("cannot read pg_authid")
    finally:
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
        admin.close()


# Secret Manager variant (runs inside the migration Cloud Run Job)


class _Tokens:
    def token(self) -> str:
        return "fake-token"


def _cloud_client(versions: list[dict[str, str]], calls: list[tuple[str, str, bytes]]):  # type: ignore[no-untyped-def]
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.content))
        if request.method == "GET":
            return httpx.Response(200, json={"versions": versions})
        return httpx.Response(200, json={"name": "v1"})

    return httpx.Client(transport=httpx.MockTransport(handler))


class _Conn:
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_provision_cloud_stores_the_url_and_sets_the_role(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import base64
    import json

    set_to: list[str] = []
    monkeypatch.setattr(p.psycopg, "connect", lambda url: _Conn())
    monkeypatch.setattr(
        p, "set_role_password", lambda conn, pw, role="lifesci_mcp": set_to.append(pw)
    )
    calls: list[tuple[str, str, bytes]] = []
    done = p.provision_cloud(
        "postgresql://lifesci:ownerpw@10.1.2.3:5432/lifesci",
        "your-gcp-project-id",
        "mcp-database-url",
        tokens=_Tokens(),  # type: ignore[arg-type]
        http=_cloud_client([], calls),
    )
    assert done == ["mcp-database-url"]
    assert [c[0] for c in calls] == ["GET", "POST"]
    assert calls[1][1].endswith("/secrets/mcp-database-url:addVersion")
    stored = base64.b64decode(json.loads(calls[1][2])["payload"]["data"]).decode()
    parts = urlsplit(stored)
    assert (parts.username, parts.hostname, parts.password) == (
        "lifesci_mcp",
        "10.1.2.3",
        set_to[0],
    )
    assert "ownerpw" not in stored
    assert set_to[0] not in capsys.readouterr().out


def test_provision_cloud_leaves_an_existing_version_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        p.psycopg, "connect", lambda url: pytest.fail("must not connect")
    )
    calls: list[tuple[str, str, bytes]] = []
    done = p.provision_cloud(
        "postgresql://u:p@h/d", "your-gcp-project-id", "mcp-database-url",
        tokens=_Tokens(), http=_cloud_client([{"name": "v1"}], calls),  # type: ignore[arg-type]
    )  # fmt: skip
    assert done == [] and [c[0] for c in calls] == ["GET"]


def test_provision_cloud_rotate_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p.psycopg, "connect", lambda url: _Conn())
    monkeypatch.setattr(
        p, "set_role_password", lambda conn, pw, role="lifesci_mcp": None
    )
    calls: list[tuple[str, str, bytes]] = []
    done = p.provision_cloud(
        "postgresql://u:p@h/d", "your-gcp-project-id", "mcp-database-url", rotate=True,
        tokens=_Tokens(), http=_cloud_client([{"name": "v1"}], calls),  # type: ignore[arg-type]
    )  # fmt: skip
    assert done == ["mcp-database-url"] and [c[0] for c in calls] == ["POST"]


@pytest.mark.parametrize(
    ("project", "secret"), [("X", "s"), ("your-gcp-project-id", "a/b"), ("your-gcp-project-id", "")]
)
def test_provision_cloud_rejects_odd_names(project: str, secret: str) -> None:
    with pytest.raises(ValueError):
        p.provision_cloud("postgresql://u:p@h/d", project, secret)


def test_main_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert p.main(["--secret-manager", "only-one"]) == 2


def test_provision_cloud_sets_the_named_role(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import json

    roles: list[str] = []
    monkeypatch.setattr(p.psycopg, "connect", lambda url: _Conn())
    monkeypatch.setattr(
        p, "set_role_password", lambda conn, pw, role="x": roles.append(role)
    )
    calls: list[tuple[str, str, bytes]] = []
    p.provision_cloud(
        "postgresql://lifesci:ownerpw@10.1.2.3:5432/lifesci", "your-gcp-project-id", "api-database-url",
        role="lifesci_api", tokens=_Tokens(), http=_cloud_client([], calls),  # type: ignore[arg-type]
    )  # fmt: skip
    stored = base64.b64decode(json.loads(calls[1][2])["payload"]["data"]).decode()
    assert roles == ["lifesci_api"] and urlsplit(stored).username == "lifesci_api"


@pytest.mark.parametrize(
    "role", ["postgres", "lifesci", "lifesci_x; drop", "lifesci_API"]
)
def test_provision_cloud_refuses_roles_that_are_not_ours(role: str) -> None:
    with pytest.raises(ValueError):
        p.provision_cloud("postgresql://u:p@h/d", "your-gcp-project-id", "s", role=role)


def test_parse_pairs() -> None:
    assert p.parse_pairs(["mcp-database-url"]) == [("lifesci_mcp", "mcp-database-url")]
    assert p.parse_pairs(["lifesci_api:api-database-url", "lifesci_ingest:i"]) == [
        ("lifesci_api", "api-database-url"),
        ("lifesci_ingest", "i"),
    ]
    with pytest.raises(ValueError):
        p.parse_pairs([])
    with pytest.raises(ValueError):
        p.parse_pairs(["a:same", "b:same"])


def test_main_provisions_every_pair(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(p, "database_url", lambda: "postgresql://u:p@h/d")

    def fake(
        url: str, project: str, secret: str, *, role: str, rotate: bool
    ) -> list[str]:
        seen.append((role, secret, rotate))
        return [secret]

    monkeypatch.setattr(p, "provision_cloud", fake)
    code = p.main(
        [
            "--secret-manager",
            "your-gcp-project-id",
            "--rotate",
            "lifesci_api:a",
            "lifesci_ingest:i",
            "m",
        ]
    )
    assert code == 0
    assert seen == [
        ("lifesci_api", "a", True),
        ("lifesci_ingest", "i", True),
        ("lifesci_mcp", "m", True),
    ]
    assert "postgresql" not in capsys.readouterr().out
