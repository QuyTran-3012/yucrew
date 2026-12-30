from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.db import tables


def test_service_health_requires_session(client):
    assert client.get("/api/v1/service-health").status_code == 401


@pytest.mark.parametrize("worker", ["never", "ok", "lost"])
def test_service_health_states(client, signed_in, engine, worker):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(delete(tables.worker_heartbeat))
        if worker != "never":
            seen = now - timedelta(seconds=120 if worker == "lost" else 0)
            conn.execute(
                insert(tables.worker_heartbeat).values(worker_id="test", started_at=seen, seen_at=seen)
            )
        stmt = pg_insert(tables.service_state).values(singleton=True, paused=True)
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[tables.service_state.c.singleton], set_={"paused": True}
            )
        )
    response = client.get("/api/v1/service-health")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"worker", "servicePaused", "lastSeenAt"}
    assert body["worker"] == worker
    assert body["servicePaused"] is True
    assert (body["lastSeenAt"] is None) == (worker == "never")
