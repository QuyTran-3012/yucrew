# library-expected: cases/04_test.py::test_patch_preserves_omitted_field
from fastapi.testclient import TestClient

from sample import app


def test_patch_preserves_omitted_field():
    with TestClient(app) as client:
        response = client.patch('/item', json={'name': 'new'})
        cleared = client.patch('/item', json={'note': None})
    assert (response.json(), cleared.json()) == (
        {'name': 'new', 'note': 'keep'}, {'name': 'new', 'note': None}
    )
