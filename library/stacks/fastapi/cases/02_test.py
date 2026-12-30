# library-expected: cases/02_test.py::test_app_does_not_start_without_its_database
from fastapi.testclient import TestClient

from sample import create_app


async def offline():
    raise ConnectionError("database offline")


async def online():
    return object()


def test_app_does_not_start_without_its_database():
    started = False
    try:
        with TestClient(create_app(offline)):
            started = True
    except ConnectionError:
        pass
    assert not started
    with TestClient(create_app(online)) as client:
        assert client.get("/health").json() == {"status": "ok"}
