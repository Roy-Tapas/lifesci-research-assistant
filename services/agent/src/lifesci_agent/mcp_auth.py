"""Cloud Run IAM for the call from the agent to the MCP service (ADR 0005, ADR 0019).

On Cloud Run the call carries an ID token of the agent's service account, minted for the MCP
service's URL. Locally there is nothing to add: the shared MCP token header is the only check.
The token is cached by cloudauth and never logged.
"""

import os
from collections.abc import Mapping
from urllib.parse import urlsplit

from cloudauth import IdTokenSource, on_cloud_run

_sources: dict[str, IdTokenSource] = {}


def audience_of(mcp_url: str) -> str:
    """The service URL (scheme and host) that the ID token is for."""
    parts = urlsplit(mcp_url)
    return f"{parts.scheme}://{parts.netloc}"


def auth_headers(
    mcp_url: str, env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """`Authorization: Bearer <ID token>` on Cloud Run, an empty dict elsewhere."""
    environ = env if env is not None else os.environ
    if not on_cloud_run(environ):
        return {}
    audience = audience_of(mcp_url)
    source = _sources.setdefault(audience, IdTokenSource(audience, env=environ))
    return {"Authorization": f"Bearer {source.token()}"}
