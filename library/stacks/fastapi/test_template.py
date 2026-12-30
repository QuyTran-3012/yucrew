# library-expected: test_template.py::test_answer
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


# Thay bằng port và app thật.
class Port:
    def __init__(self):
        self.closed = False

    def read(self, key):
        return {"name": "a"} if key == "known" else None

    async def close(self):
        self.closed = True


def create_app(port):
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await port.close()

    app = FastAPI(lifespan=lifespan)

    @app.get("/items/{key}")
    def get_item(key: str):
        item = port.read(key)
        if item is None:
            raise HTTPException(404)
        return item

    return app


@pytest.fixture
def port():
    return Port()


# Thay đường dẫn và nội dung theo API thật.
def test_answer(port):
    with TestClient(create_app(port)) as client:
        answer = client.get("/items/known")
        assert (answer.status_code, answer.json()) == (200, {"name": "a"})


def test_refusal(port):
    with TestClient(create_app(port)) as client:
        assert client.get("/items/missing").status_code == 404


def test_shutdown_closes_port(port):
    with TestClient(create_app(port)):
        assert not port.closed
    assert port.closed
