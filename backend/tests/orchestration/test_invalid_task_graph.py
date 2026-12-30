"""Graph task hỏng trong DB: request bị chặn có lý do, không dispatch, worker không dừng."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from aegisflow.orchestration.schedule import schedule_next
from aegisflow.orchestration.worker import run_until_idle
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_task_source import source_fixture  # noqa: F401

REASON = "invalid_task_dependencies"


def corrupt(engine, request_id, kind):
    """Sửa thẳng payload plan: hợp đồng Plan không cho tạo graph hỏng qua đường thường."""
    with engine.begin() as conn:
        row = conn.execute(select(t.plan).where(t.plan.c.request_id == request_id)).one()
        payload = dict(row.payload)
        tasks = [dict(task) for task in payload["tasks"]]
        first = tasks[0]
        if kind == "cycle":
            first["depends_on"] = [first["key"]]
        elif kind == "missing":
            first["depends_on"] = ["TASK-404"]
        else:  # bỏ tiền đề mà task khác còn phụ thuộc
            assert tasks[1]["depends_on"] == [first["key"]]
            tasks = tasks[1:]
        conn.execute(
            update(t.plan).where(t.plan.c.request_id == request_id).values(payload=payload | {"tasks": tasks})
        )


def blocked_events(conn, request_id):
    return conn.scalars(
        select(t.event.c.payload["reason"].astext).where(
            t.event.c.type == "request.blocked", t.event.c.payload["requestId"].astext == request_id
        )
    ).all()


@pytest.mark.parametrize("kind", ["cycle", "missing", "removed"])
def test_invalid_task_graph_stops_before_dispatch(source_fixture, kind):  # noqa: F811
    case = source_fixture
    corrupt(case.engine, case.data.request_id, kind)
    query = select(t.request).where(t.request.c.id == case.data.request_id)
    with case.engine.begin() as conn:
        before = set(conn.scalars(select(t.stage_run.c.id)))
        row = conn.execute(query).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        row = conn.execute(query).one()
        assert (row.status, row.blocked_reason) == ("blocked", REASON)
        assert set(conn.scalars(select(t.stage_run.c.id))) == before
        assert blocked_events(conn, row.id) == [REASON]


@pytest.mark.parametrize("moment", ["before_dispatch", "queued", "running"])
@pytest.mark.parametrize("kind", ["cycle", "missing"])
def test_worker_blocks_broken_graph_and_serves_healthy_request(
    client, signed_in, member_project, bind_repository, engine, tmp_path, moment, kind
):
    store = BlobStore(tmp_path)
    fake = FakeAdapter(REGISTRY)
    seen: list[str] = []
    broken: list[str] = []

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            seen.append(stage_input.request_id)
            if moment == "running" and broken == [stage_input.request_id]:
                corrupt(engine, broken.pop(), kind)
            return fake.run(stage_input, output_dir, stop)

    def work():
        return run_until_idle(engine, store, Adapter(), REGISTRY, EnginePolicy())

    ids, projects = [], []
    for name in ("graph-broken", "graph-healthy"):
        project = member_project(name)
        bind_repository(project)
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={"title": name, "workflow": "small-change", "touchesUi": False, "draft": False},
            headers=signed_in | {"Idempotency-Key": name},
        )
        assert response.status_code == 201
        projects.append(project)
    work()
    for project in projects:
        with engine.connect() as conn:
            row = conn.execute(select(t.request).where(t.request.c.project_id == project)).one()
            gate = conn.execute(select(t.gate).where(t.gate.c.project_id == project)).one()
        response = client.post(
            f"/api/v1/projects/{project}/requests/{row.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": "plan",
                "revision": 1,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {"Idempotency-Key": f"approve-{project}", "If-Match": etag_of(gate.gate_run_id, 1)},
        )
        assert response.status_code == 200
        ids.append(row.id)
    bad, good = ids
    if moment == "queued":
        relay(engine, REGISTRY)
        with engine.connect() as conn:
            assert conn.scalar(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.request_id == bad, t.stage_run.c.status == "queued"
                )
            )
    if moment == "running":
        broken.append(bad)
    else:
        corrupt(engine, bad, kind)
    seen.clear()

    work()

    assert seen.count(bad) == (1 if moment == "running" else 0)
    assert good in seen
    assert work() == 0  # không còn việc lặp lại
    with engine.connect() as conn:
        rows = {r.id: r for r in conn.execute(select(t.request).where(t.request.c.id.in_(ids)))}
        assert (rows[bad].status, rows[bad].blocked_reason) == ("blocked", REASON)
        assert rows[good].status == "pr_open"
        assert blocked_events(conn, bad) == [REASON]
        assert not conn.scalar(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == bad, t.stage_run.c.status.in_(("queued", "running"))
            )
        )
