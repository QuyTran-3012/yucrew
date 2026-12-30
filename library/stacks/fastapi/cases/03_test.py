# library-expected: cases/03_test.py::test_retry_is_idempotent
from fastapi.testclient import TestClient

from sample import app


def test_retry_is_idempotent():
    with TestClient(app) as client:
        client.post('/orders', json={'item': 'book'}, headers={'Idempotency-Key': 'one'})
        retry = client.post('/orders', json={'item': 'book'}, headers={'Idempotency-Key': 'one'})
        rows = client.get('/orders').json()
        conflict = client.post('/orders', json={'item': 'pen'}, headers={'Idempotency-Key': 'one'})
    assert (retry.json(), rows, conflict.status_code) == (
        {'item': 'book'}, [{'item': 'book'}], 409
    )
