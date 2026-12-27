"""One-off setup of the MCP database role's password and the local MCP token.

In the cloud the same step runs inside the migration Cloud Run Job with
``python -m retrieval.provision --secret-manager PROJECT_ID [--rotate] ROLE:SECRET_ID ...``
(a bare ``SECRET_ID`` means the MCP role): for each pair the password is generated in the job, set
on the role, and stored only as a new version of that Secret Manager secret (the whole connection
URL). It never reaches the laptop, a file, a log or a command line. The roles are the read-only
``lifesci_mcp``, the API role ``lifesci_api`` and the ingestion role ``lifesci_ingest`` (migrations
005 and 009); the owner URL stays in its own secret and is used by the migration job alone.

Run with ``uv run python -m retrieval.provision`` after migration 005. It generates secrets,
sets the role password and appends ``MCP_DATABASE_URL`` and ``MCP_TOKEN`` to ``.env``. It
prints nothing but the names of the keys it wrote. A key that is already set is left alone.
"""

import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import psycopg
from cloudauth import AccessTokenSource
from dotenv import load_dotenv
from psycopg import sql

from retrieval.migrate import database_url

ROLE = "lifesci_mcp"
ROLE_RE = re.compile(r"^lifesci_[a-z]{2,16}$")
ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


def mcp_database_url(owner_url: str, password: str, role: str = ROLE) -> str:
    """The owner's connection URL with the user and password replaced by the MCP role's."""
    parts = urlsplit(owner_url)
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{quote(role, safe='')}:{quote(password, safe='')}@{host}"
    if parts.port is not None:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def set_role_password(
    conn: psycopg.Connection, password: str, role: str = ROLE
) -> None:
    """ALTER ROLE ... PASSWORD. The password is bound as a literal, never logged."""
    query = sql.SQL("ALTER ROLE {} PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(password)
    )
    conn.execute(query)
    conn.commit()


def append_env(path: Path, values: dict[str, str]) -> None:
    """Append ``KEY=value`` lines, starting on a new line if the file does not end in one."""
    if not values:
        return
    existing = path.read_bytes() if path.exists() else b""
    prefix = b"" if not existing or existing.endswith(b"\n") else b"\n"
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    with path.open("ab") as handle:
        handle.write(prefix + lines.encode("utf-8"))


def provision(owner_url: str, env_path: Path = ENV_FILE) -> list[str]:
    """Create what is missing and return the names of the keys written to ``env_path``."""
    written: dict[str, str] = {}
    if not os.environ.get("MCP_DATABASE_URL"):
        password = secrets.token_hex(24)
        with psycopg.connect(owner_url) as conn:
            set_role_password(conn, password)
        written["MCP_DATABASE_URL"] = mcp_database_url(owner_url, password)
    if not os.environ.get("MCP_TOKEN"):
        written["MCP_TOKEN"] = secrets.token_hex(24)
    append_env(env_path, written)
    return list(written)


SECRET_API = "https://secretmanager.googleapis.com/v1"
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


def secret_has_version(
    project: str, secret: str, tokens: AccessTokenSource, http: httpx.Client
) -> bool:
    """True if the secret already has an enabled version. Lists metadata only, never a value."""
    response = http.get(
        f"{SECRET_API}/projects/{project}/secrets/{secret}/versions",
        params={"pageSize": "1", "filter": "state:ENABLED"},
        headers={"Authorization": f"Bearer {tokens.token()}"},
    )
    response.raise_for_status()
    return bool(response.json().get("versions"))


def add_secret_version(
    project: str,
    secret: str,
    value: str,
    tokens: AccessTokenSource,
    http: httpx.Client,
) -> None:
    import base64

    response = http.post(
        f"{SECRET_API}/projects/{project}/secrets/{secret}:addVersion",
        json={"payload": {"data": base64.b64encode(value.encode()).decode()}},
        headers={"Authorization": f"Bearer {tokens.token()}"},
    )
    response.raise_for_status()


def provision_cloud(
    owner_url: str,
    project: str,
    secret: str,
    *,
    role: str = ROLE,
    rotate: bool = False,
    tokens: AccessTokenSource | None = None,
    http: httpx.Client | None = None,
) -> list[str]:
    """Set a role's password and store its URL in Secret Manager. Returns what it did, as names
    only. Without ``rotate`` an existing version is left alone."""
    if (
        not PROJECT_RE.match(project)
        or not SECRET_RE.match(secret)
        or not ROLE_RE.match(role)
    ):
        raise ValueError("invalid project or secret name")
    source = tokens or AccessTokenSource()
    client = http or httpx.Client(timeout=10.0)
    if not rotate and secret_has_version(project, secret, source, client):
        return []
    password = secrets.token_hex(24)
    with psycopg.connect(owner_url) as conn:
        set_role_password(
            conn, password, role
        )  # first: a stored URL is always a working one
    add_secret_version(
        project, secret, mcp_database_url(owner_url, password, role), source, client
    )
    return [secret]


def parse_pairs(items: list[str]) -> list[tuple[str, str]]:
    """``SECRET`` means the MCP role; ``ROLE:SECRET`` names the role. Raises ValueError."""
    pairs = []
    for item in items:
        role, _, secret = item.rpartition(":")
        pairs.append((role or ROLE, secret))
    if not pairs or len({secret for _, secret in pairs}) != len(pairs):
        raise ValueError("give at least one distinct ROLE:SECRET")
    return pairs


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--secret-manager"]:
        rest = args[2:]
        rotate = "--rotate" in rest
        try:
            pairs = parse_pairs([a for a in rest if a != "--rotate"])
        except ValueError:
            pairs = []
        if len(args) < 3 or not pairs:
            print("usage: --secret-manager PROJECT_ID [--rotate] [ROLE:]SECRET_ID ...")
            return 2
        owner_url = database_url()
        done: list[str] = []
        for role, secret in pairs:
            done += provision_cloud(
                owner_url, args[1], secret, role=role, rotate=rotate
            )
        print("stored: " + (", ".join(done) if done else "nothing (already set)"))
        return 0
    url = database_url()  # loads .env
    load_dotenv()
    names = provision(url)
    print("wrote: " + (", ".join(names) if names else "nothing (already set)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
