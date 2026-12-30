# library-expected: templates/dependency_test.py::test_dependency
from collections.abc import AsyncIterator
import asyncio
import pytest
from fastapi import HTTPException, Request
from sample import current_principal, resource


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_dependency() -> None:
    class Client:
        closed = False

        async def aclose(self) -> None:
            self.closed = True

    client = Client()
    async def factory() -> Client:
        return client

    generator: AsyncIterator[Client] = resource(factory)
    assert await anext(generator) is client
    with pytest.raises(ValueError):
        await generator.athrow(ValueError("failure"))
    assert client.closed
    cancelled = Client()
    async def cancelled_factory() -> Client:
        return cancelled
    gen = resource(cancelled_factory)
    await anext(gen)
    with pytest.raises(asyncio.CancelledError):
        await gen.athrow(asyncio.CancelledError())
    assert cancelled.closed
    request = Request({"type": "http", "state": {"principal": "alice"}})
    assert current_principal(request) == "alice"
    with pytest.raises(HTTPException) as exc:
        current_principal(Request({"type": "http", "state": {}}))
    assert exc.value.status_code == 401
