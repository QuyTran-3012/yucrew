"""Tạm dừng toàn bộ request của một project."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.claim import NotClaimed, claim
from aegisflow.orchestration.policy import EnginePolicy


@pytest.fixture
def project(member_project, bind_repository):
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


def _preview(client, headers, project_id):
    return client.get(f"/api/v1/projects/{project_id}/requests/pause-all", headers=headers)


def _pause_all(client, headers, project_id, digest, key=None):
    return client.post(
        f"/api/v1/projects/{project_id}/requests/pause-all",
        json={"digest": digest},
        headers=headers | {"Idempotency-Key": key or uuid.uuid4().hex},
    )


def _resume(client, headers, db, project_id, request_id):
    revision = db.execute(
        select(tables.request.c.revision).where(tables.request.c.id == request_id)
    ).scalar_one()
    return client.post(
        f"/api/v1/projects/{project_id}/requests/{request_id}/resume",
        json={"revision": revision},
        headers=headers | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(request_id, revision)},
    )


def _add_live_attempt(engine, client, project_id, request_id):
    run_id, attempt_id = uuid.uuid4().hex, uuid.uuid4().hex
    stage_id = client.app.state.registry.workflows["feature"].planning[0]
    with engine.begin() as conn:
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project_id,
                id=run_id,
                request_id=request_id,
                stage_id=stage_id,
                scope="request",
                revision=1,
                status="running",
            )
        )
        conn.execute(
            insert(tables.attempt).values(
                project_id=project_id,
                id=attempt_id,
                request_id=request_id,
                stage_run_id=run_id,
                generation=1,
                policy_epoch=0,
            )
        )
    return run_id


def test_pause_all_previews_and_pauses_only_its_project(
    client, db, engine, signed_in, project, member_project, bind_repository, make_request
):
    waiting = make_request(project, status="waiting_approval")
    running = make_request(project, status="running")
    run_id = _add_live_attempt(engine, client, project, running)
    draft = make_request(project, draft=True)
    paused = make_request(project, status="paused", previous_status="planning")
    blocked = make_request(project, status="blocked")
    merged = make_request(project, status="merged")
    cancelled = make_request(project, status="cancelled")
    failed = make_request(project, status="failed")
    merging = make_request(project, status="pr_open")
    closing = make_request(project, status="pr_open")
    with engine.begin() as conn:
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project, id=uuid.uuid4().hex, request_id=merging, kind="merge", status="intended"
            )
        )
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project, id=uuid.uuid4().hex, request_id=closing, kind="close_pr", status="unknown"
            )
        )
    other = member_project("other")
    bind_repository(other)
    untouched = make_request(other, status="running")

    preview = _preview(client, signed_in, project)
    assert preview.status_code == 200
    body = preview.json()
    assert {item["id"] for item in body["requests"]} == {waiting, running, blocked}
    assert {item["id"] for item in body["requests"]}.isdisjoint({draft, paused, merged, cancelled, failed})
    assert {item["id"] for item in body["inProgress"]} == {merging, closing}
    assert {item["reason"] for item in body["inProgress"]} == {"merge_in_progress", "close_in_progress"}
    assert all(
        set(item) == {"id", "key", "title", "status", "revision", "running"} for item in body["requests"]
    )
    assert next(item for item in body["requests"] if item["id"] == running)["running"] is True
    before_other = db.execute(select(tables.request).where(tables.request.c.project_id == other)).all()
    before_other_events = db.execute(select(tables.event).where(tables.event.c.project_id == other)).all()
    assert db.execute(select(tables.event).where(tables.event.c.project_id == project)).all() == []

    response = _pause_all(client, signed_in, project, body["digest"], key="pause-all")
    assert response.status_code == 200
    assert {(item["id"], item["result"]) for item in response.json()["value"]["results"]} == {
        (waiting, "paused"),
        (running, "pausing"),
        (blocked, "paused"),
        (merging, "merge_in_progress"),
        (closing, "close_in_progress"),
    }
    assert _pause_all(client, signed_in, project, body["digest"], key="pause-all").json() == response.json()
    db.rollback()
    statuses = dict(
        db.execute(
            select(tables.request.c.id, tables.request.c.status).where(tables.request.c.project_id == project)
        ).all()
    )
    assert statuses[waiting] == statuses[running] == "paused"
    assert statuses[failed] == "failed"
    assert (statuses[merging], statuses[closing]) == ("pr_open", "pr_open")
    with engine.begin() as conn:
        assert claim(conn, project, run_id, "worker", policy=EnginePolicy()) == NotClaimed(reason="paused")
    assert len(db.execute(select(tables.event).where(tables.event.c.project_id == project)).all()) == 3
    assert len(db.execute(select(tables.outbox).where(tables.outbox.c.project_id == project)).all()) == 3
    assert (
        db.execute(select(tables.request).where(tables.request.c.project_id == other)).all() == before_other
    )
    assert (
        db.execute(select(tables.event).where(tables.event.c.project_id == other)).all()
        == before_other_events
    )
    assert dict(
        db.execute(
            select(tables.request.c.id, tables.request.c.status).where(tables.request.c.id == untouched)
        ).all()
    ) == {untouched: "running"}


@pytest.mark.parametrize("change", ["new", "revision", "finished"])
def test_pause_all_rejects_any_changed_preview_without_writes(
    client, db, signed_in, project, make_request, change
):
    request_id = make_request(project, status="planning")
    preview = _preview(client, signed_in, project).json()
    if change == "new":
        make_request(project, status="running")
    elif change == "revision":
        db.execute(update(tables.request).where(tables.request.c.id == request_id).values(revision=2))
    else:
        db.execute(update(tables.request).where(tables.request.c.id == request_id).values(status="merged"))
    db.commit()
    before = db.execute(select(tables.request).where(tables.request.c.project_id == project)).all()

    response = _pause_all(client, signed_in, project, preview["digest"])
    assert response.status_code == 412
    db.rollback()
    assert db.execute(select(tables.request).where(tables.request.c.project_id == project)).all() == before
    assert db.execute(select(tables.event)).all() == []
    assert db.execute(select(tables.outbox)).all() == []


def test_pause_all_and_project_entry_races_do_not_leave_a_running_request_outside_preview(
    client, db, signed_in, project, make_request
):
    request_id = make_request(project, status="running")
    preview = _preview(client, signed_in, project).json()
    barrier = Barrier(2)

    def pause():
        barrier.wait(timeout=10)
        return _pause_all(client, signed_in, project, preview["digest"], key="race-pause")

    def create():
        barrier.wait(timeout=10)
        return client.post(
            f"/api/v1/projects/{project}/requests",
            json={"title": "Race", "workflow": "feature", "touchesUi": False},
            headers=signed_in | {"Idempotency-Key": "race-create"},
        )

    with ThreadPoolExecutor(2) as pool:
        paused, created = [future.result(timeout=30) for future in (pool.submit(pause), pool.submit(create))]
    assert created.status_code == 201
    assert paused.status_code in (200, 412)
    db.rollback()
    if paused.status_code == 200:
        assert {
            item["id"] for item in paused.json()["value"]["results"] if item["result"] != "merge_in_progress"
        } == {request_id}
        assert not db.execute(
            select(tables.request.c.id).where(
                tables.request.c.project_id == project,
                tables.request.c.status == "running",
            )
        ).all()


def test_pause_all_paused_requests_resume_individually(client, db, signed_in, project, make_request):
    planning = make_request(project, status="planning")
    waiting = make_request(project, status="waiting_approval")
    preview = _preview(client, signed_in, project).json()
    assert _pause_all(client, signed_in, project, preview["digest"]).status_code == 200
    assert _resume(client, signed_in, db, project, planning).status_code == 200
    assert _resume(client, signed_in, db, project, waiting).status_code == 200
    db.rollback()
    assert dict(
        db.execute(
            select(tables.request.c.id, tables.request.c.status).where(
                tables.request.c.id.in_((planning, waiting))
            )
        ).all()
    ) == {planning: "planning", waiting: "waiting_approval"}


def test_pause_all_empty_preview_records_no_request_event_or_outbox(client, db, signed_in, project):
    preview = _preview(client, signed_in, project).json()
    response = _pause_all(client, signed_in, project, preview["digest"])
    assert response.json()["value"] == {"results": []}
    db.rollback()
    assert db.execute(select(tables.event).where(tables.event.c.project_id == project)).all() == []
    assert db.execute(select(tables.outbox).where(tables.outbox.c.project_id == project)).all() == []


@pytest.mark.parametrize("entry", ["submit", "resume"])
def test_pause_all_and_submit_or_resume_race_without_deadlock(
    client, db, signed_in, project, make_request, entry
):
    request_id = make_request(
        project,
        draft=entry == "submit",
        status="paused" if entry == "resume" else "planning",
        previous_status="planning" if entry == "resume" else None,
    )
    preview = _preview(client, signed_in, project).json()
    barrier = Barrier(2)

    def pause():
        barrier.wait(timeout=10)
        return _pause_all(client, signed_in, project, preview["digest"], key=f"{entry}-pause")

    def enter():
        barrier.wait(timeout=10)
        return _resume(client, signed_in, db, project, request_id)

    with ThreadPoolExecutor(2) as pool:
        paused, entered = [future.result(timeout=30) for future in (pool.submit(pause), pool.submit(enter))]
    assert paused.status_code in (200, 412)
    assert entered.status_code == 200


def test_pause_all_hides_foreign_project_and_requires_digest_and_owner(
    client, db, engine, signed_in, owner, project, make_project, app
):
    foreign = make_project("foreign")
    missing = client.get("/api/v1/projects/no-such-project/requests/pause-all", headers=signed_in)
    foreign_response = client.get(f"/api/v1/projects/{foreign}/requests/pause-all", headers=signed_in)
    assert missing.status_code == 404
    assert {key: foreign_response.json()[key] for key in ("code", "message")} == {
        key: missing.json()[key] for key in ("code", "message")
    }
    assert (
        client.post(
            f"/api/v1/projects/{project}/requests/pause-all",
            json={},
            headers=signed_in | {"Idempotency-Key": "missing-digest"},
        ).status_code
        == 422
    )
    manager = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(tables.actor).values(id=manager, kind="manager", name="manager"))
        conn.execute(insert(tables.project_member).values(project_id=project, actor_id=manager))
    app.dependency_overrides[require_actor] = lambda: Actor(id=manager, kind="manager")
    assert _preview(client, signed_in, project).status_code == 200
    preview = _preview(client, signed_in, project).json()
    response = _pause_all(client, signed_in, project, preview["digest"])
    assert (response.status_code, response.json()["code"]) == (403, "owner_required")
    app.dependency_overrides.clear()
