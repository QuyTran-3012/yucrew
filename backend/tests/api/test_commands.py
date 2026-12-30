import hashlib
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import pytest
from sqlalchemy import event, func, select, text, update

from aegisflow.api import commands, requests
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    Pending,
    PreconditionRequired,
    Recorded,
    Stale,
    check_version,
    lock_key,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.events import append_event, enqueue

COOKIE = "__Host-aegisflow"
COUNTED = (tables.request, tables.event, tables.outbox, tables.idempotency_record)


class Body(Contract):
    note: str = "a"


@pytest.fixture
def project(member_project, bind_repository) -> str:
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


def create(client, headers, project_id, key="k1", **body):
    payload = {"title": "Sửa ghi chú", "workflow": "feature", "touchesUi": False} | body
    return client.post(
        f"/api/v1/projects/{project_id}/requests",
        json=payload,
        headers=headers | {"Idempotency-Key": key},
    )


def status(client, project_id, key="k1", operation="create"):
    return client.get(f"/api/v1/projects/{project_id}/commands/{operation}/{key}")


def counts(db) -> list[int]:
    db.rollback()
    return [db.scalar(select(func.count()).select_from(table)) for table in COUNTED]


def context(app, client, project_id, owner, *, key="k1", if_match=None) -> CommandContext:
    return CommandContext(
        engine=app.state.engine,
        sessions=app.state.sessions,
        token=client.cookies[COOKIE],
        actor=Actor(id=owner, kind="owner"),
        project_id=project_id,
        idempotency_key=key,
        if_match=if_match,
        trace_id="trace",
    )


def test_response_lost_after_commit_replays_one_request(client, db, signed_in, project):
    create(client, signed_in, project)  # client không nhận được câu trả lời này
    replay = create(client, signed_in, project)
    assert (replay.status_code, replay.json()) == (201, {"kind": "recorded", "value": {"key": "REQ-001"}})
    assert counts(db) == [1, 1, 1, 1]


def test_same_key_different_body_conflicts(client, db, signed_in, project):
    create(client, signed_in, project)
    response = create(client, signed_in, project, title="Khác")
    assert response.status_code == 409
    body = response.json()
    assert (body["kind"], body["code"]) == ("conflict", "idempotency_conflict")
    assert body["message"] and body["trace_id"] and "Khác" not in response.text
    assert counts(db) == [1, 1, 1, 1]


def test_if_match_is_part_of_the_fingerprint(client, signed_in, project):
    assert create(client, signed_in, project).status_code == 201
    assert create(client, signed_in | {"If-Match": '"x:1"'}, project).status_code == 409


def test_same_key_is_independent_per_operation_and_project(
    app, client, db, owner, signed_in, project, member_project, bind_repository
):
    other = member_project("beta")
    bind_repository(other)
    assert create(client, signed_in, project).json()["value"] == {"key": "REQ-001"}
    assert create(client, signed_in, other, title="Khác").json()["value"] == {"key": "REQ-001"}
    response = run_command(
        context(app, client, project, owner), "control", "x", Body(), lambda conn: Recorded({"n": 1})
    )
    assert response.status_code == 200
    assert counts(db)[3] == 3


def test_in_flight_key_returns_202_then_the_stored_result(client, engine, db, owner, signed_in, project):
    status_url = f"/api/v1/projects/{project}/commands/create/k1"
    held = select(func.pg_advisory_xact_lock(lock_key(owner, project, "create", "k1")))
    with engine.connect() as other, other.begin():
        other.execute(held)
        waiting = create(client, signed_in, project)
        assert (waiting.status_code, waiting.json()) == (202, {"kind": "pending", "status_url": status_url})
        polled = client.get(status_url)
        assert (polled.status_code, polled.json()) == (202, waiting.json())
    assert counts(db) == [0, 0, 0, 0]
    assert status(client, project).status_code == 404
    created = create(client, signed_in, project)
    stored = client.get(status_url)
    assert (stored.status_code, stored.json()) == (201, created.json())


def test_concurrent_requests_with_one_key_create_one_request(client, db, signed_in, project):
    with ThreadPoolExecutor(8) as pool:
        responses = list(pool.map(lambda _: create(client, signed_in, project), range(8)))
    assert {r.status_code for r in responses} <= {201, 202}
    assert counts(db) == [1, 1, 1, 1]


def test_status_url_never_runs_the_command(client, db, signed_in, project):
    response = status(client, project)
    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert counts(db) == [0, 0, 0, 0]
    assert db.scalar(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")) == 0


@pytest.mark.parametrize("key", ["a%00b", "a b", "x" * 101])
def test_status_url_with_a_key_that_cannot_exist_is_404(client, signed_in, project, key):
    assert status(client, project, key).status_code == 404
    assert status(client, project, operation=key).status_code == 404


def test_status_url_of_another_project_is_404(client, signed_in, project, make_project):
    create(client, signed_in, project)
    foreign = status(client, make_project("foreign"))
    missing = status(client, "missing")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "not_found"
    assert status(client, "a%00b").status_code == 404


def test_permission_is_checked_before_replay(client, db, engine, signed_in, project):
    create(client, signed_in, project)
    with engine.begin() as conn:
        conn.execute(tables.project_member.delete())
    for response in (create(client, signed_in, project), status(client, project)):
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert "REQ-001" not in create(client, signed_in, project).text
    assert counts(db) == [1, 1, 1, 1]


@pytest.mark.parametrize("key", [None, "", "a b", "x" * 101, "é".encode()])
def test_invalid_idempotency_key(client, db, signed_in, project, key):
    headers = signed_in if key is None else signed_in | {"Idempotency-Key": key}
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "t", "workflow": "feature", "touchesUi": False},
        headers=headers,
    )
    assert (response.status_code, response.json()["code"]) == (422, "invalid_idempotency_key")
    assert counts(db) == [0, 0, 0, 0]


def test_session_revoked_after_the_guard_writes_nothing(
    app, client, db, engine, signed_in, project, monkeypatch
):
    """Kết nối thứ hai thu hồi phiên, chưa commit khi giao dịch ghi kiểm lại: nó phải đợi rồi từ chối."""
    sessions = app.state.sessions
    admit = sessions.use
    token_sha256 = hashlib.sha256(client.cookies[COOKIE].encode()).hexdigest()
    threads = []

    def revoke_after_admission(token):
        actor = admit(token)
        other = engine.connect()
        other.execute(
            update(tables.session)
            .where(tables.session.c.token_sha256 == token_sha256)
            .values(revoked_at=sessions.clock())
        )

        def commit():
            other.commit()
            other.close()

        threads.append(threading.Timer(0.3, commit))
        threads[-1].start()
        return actor

    monkeypatch.setattr(sessions, "use", revoke_after_admission)
    response = create(client, signed_in, project)
    for thread in threads:
        thread.join()
    assert (response.status_code, response.json()["code"]) == (401, "unauthorized")
    assert counts(db) == [0, 0, 0, 0]


def test_blocked_result_is_not_remembered(client, db, signed_in, member_project, bind_repository):
    project_id = member_project("alpha")
    assert create(client, signed_in, project_id).status_code == 422
    assert counts(db) == [0, 0, 0, 0]
    bind_repository(project_id)
    assert create(client, signed_in, project_id).status_code == 201


def write_everything(conn, project_id, actor_id, outcome):
    enqueue(conn, project_id, "topic", uuid.uuid4().hex, {})
    append_event(conn, project_id, "type", {}, actor_id=actor_id)
    return outcome


@pytest.mark.parametrize(
    ("outcome", "code", "body"),
    [
        (Conflict("busy"), 409, {"kind": "conflict", "code": "busy"}),
        (
            Stale(3, "/reload"),
            412,
            {"kind": "stale", "code": "stale", "current_revision": 3, "reload_url": "/reload"},
        ),
        (
            PreconditionRequired("/reload"),
            428,
            {"kind": "precondition_required", "code": "precondition_required", "reload_url": "/reload"},
        ),
        (
            Blocked(("active_requests",), ("REQ-001",)),
            422,
            {
                "kind": "blocked",
                "code": "blocked",
                "reasons": ["active_requests"],
                "requestKeys": ["REQ-001"],
            },
        ),
    ],
)
def test_refused_outcomes_keep_nothing(app, client, db, owner, signed_in, project, outcome, code, body):
    ctx = context(app, client, project, owner)
    response = run_command(
        ctx, "op", "x", Body(), lambda conn: write_everything(conn, project, owner, outcome)
    )
    assert response.status_code == code
    payload = json.loads(bytes(response.body))
    assert payload.pop("message")
    assert payload == body | {"trace_id": "trace"}
    assert counts(db) == [0, 0, 0, 0]
    assert db.scalar(select(tables.stream_counter.c.last_seq)) == 0


def test_stale_without_a_reload_url_points_at_the_project_snapshot(app, client, owner, signed_in, project):
    ctx = context(app, client, project, owner)
    response = run_command(ctx, "op", "x", Body(), lambda conn: PreconditionRequired())
    assert json.loads(bytes(response.body))["reload_url"] == f"/api/v1/projects/{project}/snapshot"


def test_pending_result_is_stored_and_replayed_without_running_again(
    app, client, db, owner, signed_in, project
):
    ran = []

    def handler(conn):
        ran.append(1)
        return Pending("/later")

    ctx = context(app, client, project, owner)
    first, second = (run_command(ctx, "op", "x", Body(), handler) for _ in range(2))
    assert first.status_code == second.status_code == 202
    assert json.loads(bytes(second.body)) == {"kind": "pending", "status_url": "/later"}
    assert ran == [1]
    stored = status(client, project, operation="op")
    assert (stored.status_code, stored.json()) == (202, {"kind": "pending", "status_url": "/later"})


def test_only_the_owner_may_run_a_command(app, client, owner, signed_in, project):
    ctx = context(app, client, project, owner)
    manager = replace(ctx, actor=Actor(id=owner, kind="manager"))
    with pytest.raises(ApiError) as raised:
        run_command(manager, "op", "x", Body(), lambda conn: Recorded({}))
    assert (raised.value.status, raised.value.code) == (403, "owner_required")


def test_failure_after_event_rolls_everything_back(client, db, signed_in, project, monkeypatch):
    def fail(*args):
        raise RuntimeError("after the event")

    with monkeypatch.context() as patch:
        patch.setattr(commands, "_remember", fail)
        assert create(client, signed_in, project).status_code == 500
    assert counts(db) == [0, 0, 0, 0]
    assert db.scalar(select(tables.stream_counter.c.last_seq)) == 0
    assert create(client, signed_in, project).json()["value"] == {"key": "REQ-001"}


def test_events_are_numbered_per_project_and_notify_on_commit(engine, db, make_project):
    project_id = make_project("alpha")
    with engine.connect() as listener:
        listener.execute(text("LISTEN aegisflow_event"))
        listener.commit()
        with engine.begin() as conn:
            assert append_event(conn, project_id, "a", {"n": 1}, actor_id=None) == 1
            assert append_event(conn, project_id, "b", {}, actor_id=None) == 2
        raw = listener.connection.driver_connection
        assert raw is not None
        notifications = list(raw.notifies(timeout=5, stop_after=1))
    assert [(n.channel, n.payload) for n in notifications] == [("aegisflow_event", "")]
    rows = db.execute(select(tables.event).order_by(tables.event.c.stream_seq)).all()
    assert [(r.stream_seq, r.type, r.schema_version) for r in rows] == [(1, "a", "1"), (2, "b", "1")]


def test_check_version():
    etag = etag_of("object", 2)
    assert check_version("object", 2, if_match=etag, seen_revision=2) is None
    assert check_version("object", 2, if_match=None, seen_revision=2) == PreconditionRequired()
    assert check_version("object", 2, if_match=etag, seen_revision=1) == Stale(2)
    assert check_version("object", 2, if_match=etag_of("object", 1), seen_revision=2) == Stale(2)
    assert check_version("object", 2, if_match=etag_of("other", 2), seen_revision=2) == Stale(2)


def test_lock_key_is_stable_and_separates_the_parts():
    expected = hashlib.sha256(b'["a","p","create","k"]').digest()[:8]
    assert lock_key("a", "p", "create", "k") == int.from_bytes(expected, signed=True)
    assert lock_key("a", "pc", "reate", "k") != lock_key("a", "p", "create", "k")


@contextmanager
def held_command(client, headers, project_id, monkeypatch):
    """Lệnh tạo thật (khóa `k1`) đứng yên trong handler tới khi `release` được đặt."""
    inside, release = threading.Event(), threading.Event()
    original = requests.append_event

    def wait_then_append(*args, **kwargs):
        inside.set()
        assert release.wait(20), "the command was never released"
        return original(*args, **kwargs)

    monkeypatch.setattr(requests, "append_event", wait_then_append)
    with ThreadPoolExecutor(4) as pool:
        running = pool.submit(create, client, headers, project_id)
        try:
            assert inside.wait(10), "the command never reached its handler"
            yield pool, running, release
        finally:
            release.set()


def test_running_write_does_not_block_reads_or_retries_of_its_session(
    client, signed_in, project, monkeypatch
):
    with held_command(client, signed_in, project, monkeypatch) as (pool, running, release):
        others = [
            pool.submit(client.get, "/api/v1/session"),
            pool.submit(create, client, signed_in, project),
            pool.submit(status, client, project),
        ]
        assert [other.result(timeout=5).status_code for other in others] == [200, 202, 202]
        assert not running.done()
        release.set()
        assert running.result(timeout=10).status_code == 201


def test_logout_waits_for_a_running_write(client, db, signed_in, project, monkeypatch):
    with held_command(client, signed_in, project, monkeypatch) as (pool, running, release):
        logout = pool.submit(client.delete, "/api/v1/session", headers=signed_in)
        with pytest.raises(TimeoutError):
            logout.result(timeout=0.5)
        release.set()
        assert running.result(timeout=10).status_code == 201
        assert logout.result(timeout=10).status_code == 204
    assert counts(db) == [1, 1, 1, 1]


@contextmanager
def recorded_sql(engine, after=None):
    """Mọi câu SQL chạy trên engine; `after(sql)` được gọi sau mỗi câu."""
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)
        if after:
            after(statement)

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "after_cursor_execute", record)


def test_status_url_takes_no_advisory_lock(client, engine, signed_in, project):
    with recorded_sql(engine) as statements:
        assert status(client, project).status_code == 404
    assert any("pg_locks" in sql for sql in statements)
    assert not [sql for sql in statements if re.search(r"pg_\w*advisory", sql)]


def test_status_url_sees_a_command_that_commits_between_its_two_reads(
    client, engine, signed_in, project, monkeypatch
):
    with held_command(client, signed_in, project, monkeypatch) as (_, running, release):
        finished = []

        def commit_after_the_first_read(sql):
            read = "pg_locks" in sql or ("SELECT" in sql and "FROM idempotency_record" in sql)
            if read and not release.is_set():
                release.set()
                finished.append(running.result(timeout=10))

        with recorded_sql(engine, commit_after_the_first_read):
            polled = status(client, project)
        assert [response.status_code for response in finished] == [201]
        assert (polled.status_code, polled.json()) == (201, finished[0].json())
