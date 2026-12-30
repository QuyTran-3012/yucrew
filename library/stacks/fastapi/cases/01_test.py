# library-expected: cases/01_test.py::test_internal_field_stays_inside
from fastapi.testclient import TestClient

from sample import app


def test_internal_field_stays_inside():
    with TestClient(app) as client:
        response = client.get("/me")
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"name": "Lan"}
