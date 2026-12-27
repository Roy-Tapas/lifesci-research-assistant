from lifesci_agent import mcp_auth


def test_audience_is_the_service_origin() -> None:
    assert (
        mcp_auth.audience_of("https://mcp-x.a.run.app/mcp") == "https://mcp-x.a.run.app"
    )


def test_no_headers_outside_cloud_run() -> None:
    assert mcp_auth.auth_headers("https://mcp-x.a.run.app/mcp", {}) == {}
    assert mcp_auth.auth_headers("http://mcp:8001/mcp", {}) == {}


def test_bearer_header_on_cloud_run(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    class Fake:
        def __init__(self, audience: str, env: object = None) -> None:
            self.audience = audience

        def token(self) -> str:
            return "a.b.c"

    mcp_auth._sources.clear()
    monkeypatch.setattr(mcp_auth, "IdTokenSource", Fake)
    headers = mcp_auth.auth_headers(
        "https://mcp-x.a.run.app/mcp", {"K_SERVICE": "agent"}
    )
    assert headers == {"Authorization": "Bearer a.b.c"}
    mcp_auth._sources.clear()
