"""The API must start (and pass Cloud Run's startup probe) without waiting for the database."""

from types import SimpleNamespace
from typing import Any, cast

from api.app import Deps, create_app
from fastapi.testclient import TestClient


class FakePool:
    def __init__(self) -> None:
        self.open_calls: list[dict[str, Any]] = []
        self.closed = False

    async def open(self, **kwargs: Any) -> None:
        self.open_calls.append(kwargs)

    async def close(self) -> None:
        self.closed = True


def test_startup_opens_the_pool_without_waiting_and_healthz_is_ok() -> None:
    pool = FakePool()
    app = create_app(cast(Deps, SimpleNamespace()), pool=cast(Any, pool))
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
    assert pool.open_calls == [{"wait": False}]
    assert pool.closed
