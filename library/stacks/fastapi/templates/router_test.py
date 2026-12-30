# library-expected: templates/router_test.py::test_router
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sample import Item, get_principal, get_service, router


def test_router() -> None:
    class Service:
        async def get_owned(self, key: int, owner: str) -> Item | None:
            if key == 1 and owner == "alice":
                return Item(id=1, name="one")
            return None

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_service] = lambda: Service()
    app.dependency_overrides[get_principal] = lambda: "alice"
    try:
        with TestClient(app) as client:
            assert client.get("/items/1").json() == {"id": 1, "name": "one"}
            app.dependency_overrides[get_principal] = lambda: "bob"
            assert client.get("/items/1").status_code == 404
            assert client.get("/items/no").status_code == 422
    finally:
        app.dependency_overrides.clear()
