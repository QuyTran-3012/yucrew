# library-expected: templates/app_test.py::test_app
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import pytest
from fastapi.testclient import TestClient
from sample import create_app


def test_app() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def client() -> AsyncIterator[object]:
        events.append("open")
        try:
            yield object()
        finally:
            events.append("close")

    app = create_app(client)
    with TestClient(app) as http:
        assert events == ["open"]
        assert http.get("/health").json() == {"status": "ok"}
        assert http.get("/missing").status_code == 404
    assert events == ["open", "close"]
    with pytest.raises(ValueError):
        with TestClient(app):
            raise ValueError("failure")
    assert events == ["open", "close", "open", "close"]
