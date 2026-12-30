"""API phụ thuộc dùng PostgreSQL thật."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import func, select, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.relay import redeliver, relay
from tests.orchestration.conftest import REGISTRY


@pytest.fixture
def case(member_project, make_request, bind_repository, client, signed_in, engine):
    project = member_project("dependencies")
    bind_repository(project, clone_path=None, remote_sha="a" * 40, check_source="simulated")
    ids = tuple(make_request(project) for _ in range(3))
    return project, ids, client, signed_in, engine


def url(p, r):
    return f"/api/v1/projects/{p}/requests/{r}/dependencies"


def put(case, r, needs, revision=1, key=None):
    p, _, client, headers, _ = case
    return client.put(
        url(p, r),
        json={"needs": needs, "seenRevision": revision},
        headers=headers
        | {
            "If-Match": etag_of(r, revision),
            "Idempotency-Key": key or uuid.uuid4().hex,
        },
    )


def test_replace_read_clear_and_idempotency(case):
    p, (a, b, c), client, headers, engine = case
    key = uuid.uuid4().hex
    first = put(case, a, [c, b], key=key)
    assert first.status_code == 200
    assert put(case, a, [c, b], key=key).json() == first.json()
    data = client.get(url(p, a), headers=headers).json()
    assert data["revision"] == 2 and data["editable"] is True
    assert [item["id"] for item in data["needs"]] == [b, c]
    assert all(item["satisfied"] is False for item in data["needs"])
    assert client.get(url(p, b), headers=headers).json()["neededBy"][0]["id"] == a
    assert put(case, a, [b, c], 2).status_code == 200
    assert put(case, a, [], 2).status_code == 200
    with engine.connect() as conn:
        events = conn.execute(
            select(t.event)
            .where(t.event.c.type == "request.dependencies_changed")
            .order_by(t.event.c.stream_seq)
        ).all()
        assert [e.payload for e in events] == [
            {"requestId": a, "before": [], "after": sorted([b, c])},
            {"requestId": a, "before": sorted([b, c]), "after": []},
        ]
        assert conn.scalar(select(t.request.c.revision).where(t.request.c.id == a)) == 3
        assert conn.scalar(select(func.count()).select_from(t.request_dependency)) == 0
    audit = client.get(f"/api/v1/projects/{p}/audit", params={"requestId": a}, headers=headers).json()
    assert [row["action"] for row in audit["items"]] == ["request.dependencies_changed"] * 2


def test_stale_and_unknown_are_atomic(case, make_project, make_request):
    p, (a, b, _), _, _, engine = case
    foreign = make_request(make_project("foreign"))
    assert put(case, a, [b]).status_code == 200
    assert put(case, a, [], 1).status_code == 412
    for item in (foreign, "missing"):
        result = put(case, a, [item], 2)
        assert result.status_code == 422 and result.json()["reasons"] == ["dependency_unknown"]
        assert item not in result.text
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.revision).where(t.request.c.id == a)) == 2
        assert conn.scalars(select(t.request_dependency.c.needs_request_id)).all() == [b]


def test_opposite_concurrent_puts(case):
    _, (a, b, _), _, _, _ = case
    barrier = Barrier(2, timeout=10)

    def run(pair):
        barrier.wait()
        return put(case, pair[0], [pair[1]])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ((a, b), (b, a))))
    assert sorted(r.status_code for r in results) == [200, 422]
    assert next(r for r in results if r.status_code == 422).json()["reasons"] == ["dependency_cycle"]


def test_removing_waiting_dependency_starts_request(case):
    p, (a, b, _), _, _, engine = case
    assert put(case, a, [b]).status_code == 200
    from aegisflow.events import enqueue

    with engine.begin() as conn:
        enqueue(conn, p, "request.submitted", "submit:" + a, {"request_id": a})
    relay(engine, REGISTRY)
    assert put(case, a, [], 2).status_code == 200
    redeliver(engine, REGISTRY)
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.base_sha).where(t.request.c.id == a)) == "a" * 40


def test_satisfaction_uses_proven_base(case):
    p, (a, b, c), client, headers, engine = case
    assert put(case, a, [b, c]).status_code == 200
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == p)
            .values(check_source="real")
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id.in_((b, c)))
            .values(status="merged", merge={"sha": "b" * 40})
        )
        conn.execute(
            update(t.request_dependency)
            .where(t.request_dependency.c.needs_request_id == c)
            .values(proven_base_sha="a" * 40)
        )
    data = client.get(url(p, a), headers=headers).json()
    assert [(x["id"], x["satisfied"]) for x in data["needs"]] == [(b, False), (c, True)]


@pytest.mark.parametrize(
    "reason",
    ["dependency_self", "dependency_cycle", "dependency_limit", "dependency_closed", "dependency_locked"],
)
def test_refusals_preserve_edges_and_revision(case, reason):
    p, (a, b, c), _, _, engine = case
    assert put(case, a, [b]).status_code == 200
    needs = {
        "dependency_self": [a],
        "dependency_cycle": [c],
        "dependency_limit": [str(i) for i in range(21)],
        "dependency_closed": [c],
        "dependency_locked": [],
    }[reason]
    if reason == "dependency_cycle":
        assert put(case, c, [a]).status_code == 200
    with engine.begin() as conn:
        if reason == "dependency_closed":
            conn.execute(update(t.request).where(t.request.c.id == c).values(status="cancelled"))
        if reason == "dependency_locked":
            conn.execute(update(t.request).where(t.request.c.id == a).values(base_sha="a" * 40))
    result = put(case, a, needs, 2)
    assert result.status_code == 422 and result.json()["reasons"] == [reason]
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.revision).where(t.request.c.id == a)) == 2
        assert conn.scalars(
            select(t.request_dependency.c.needs_request_id).where(t.request_dependency.c.request_id == a)
        ).all() == [b]


def test_cancelled_dependency_removal_requires_resume(case, db):
    from tests.api.test_controls import control

    p, (a, b, _), client, headers, engine = case
    assert put(case, a, [b]).status_code == 200
    assert control(client, headers, db, p, b, "cancel").status_code == 200
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == a)).one()
        assert row.blocked_reason == "dependency_cancelled"
        revision = row.revision
    assert put(case, a, [], revision).status_code == 200
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == a))
            == "dependency_cancelled"
        )
    assert control(client, headers, db, p, a, "resume").status_code == 200
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == a)).one()
        assert row.blocked_reason is None and row.base_sha == "a" * 40


def test_missing_request_is_404(case, make_project, make_request):
    p, _, client, headers, _ = case
    foreign = make_request(make_project("other"))
    results = [client.get(url(p, r), headers=headers) for r in ("missing", foreign)]
    assert all(r.status_code == 404 and r.json()["code"] == "not_found" for r in results)
    assert put(case, foreign, []).status_code == 404


def test_member_cannot_replace(case, app):
    from sqlalchemy import insert

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    p, (a, b, _), _, _, engine = case
    member = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=member, kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(project_id=p, actor_id=member))
    app.dependency_overrides[require_actor] = lambda: Actor(id=member, kind="manager")
    try:
        response = put(case, a, [b])
        assert response.status_code == 403
        with engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(t.request_dependency)) == 0
    finally:
        app.dependency_overrides.clear()
