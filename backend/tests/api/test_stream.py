import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

from aegisflow.api.sessions import revoke
from aegisflow.api.stream import prune_events
from aegisflow.db import tables
from aegisflow.events import append_event

from .test_event_hub import emit, wait_for
from .test_event_hub import live as live


def frame(response):
    lines = []
    while True:
        line = response.readline().decode().rstrip("\r\n")
        if not line:
            return lines
        lines.append(line)


def change(response):
    while True:
        lines = frame(response)
        if any(line == "event: change" for line in lines):
            return json.loads(next(line[6:] for line in lines if line.startswith("data: ")))
        assert lines, "stream closed"


def test_reconnect_with_last_event_id_continues_without_repeats(live, engine, member_project):
    project = member_project("one")
    emit(engine, project, 3)
    response = live[1](project, **{"Last-Event-ID": "1"})
    assert response.status == 200
    assert response.getheader("Cache-Control") == "no-store"
    assert response.getheader("X-Accel-Buffering") == "no"
    assert response.getheader("Content-Type").startswith("text/event-stream")
    assert [change(response)["stream_seq"] for _ in range(2)] == [2, 3]


def test_last_event_id_wins_over_after(live, engine, member_project):
    project = member_project("one")
    emit(engine, project, 2)
    assert change(live[1](project, "?after=invalid", **{"Last-Event-ID": "1"}))["stream_seq"] == 2


@pytest.mark.parametrize("cursor", ["-1", "1.0", "", "x", str(2**63), "+1", " 1"])
def test_invalid_cursor_is_rejected_before_start(live, member_project, cursor):
    response = live[1](member_project("one"), f"?after={quote(cursor)}")
    assert response.status == 422
    assert json.loads(response.read())["code"] == "invalid_cursor"


def test_expired_and_future_cursors_ask_for_resync(live, engine, member_project):
    project = member_project("one")
    emit(engine, project, 3)
    with engine.begin() as conn:
        conn.execute(delete(tables.event).where(tables.event.c.stream_seq < 3))
    for cursor, reason in [(0, "cursor_expired"), (4, "cursor_ahead")]:
        response = live[1](project, f"?after={cursor}")
        assert frame(response) == ["event: resync", f'data: {{"reason":"{reason}"}}']
        assert response.read() == b""


def test_event_arrives_within_one_poll_when_notify_is_off(live, engine, member_project):
    project = member_project("one")
    response = live[1](project)
    with engine.begin() as conn:
        conn.execute(
            update(tables.stream_counter)
            .where(tables.stream_counter.c.project_id == project)
            .values(last_seq=1)
        )
        conn.execute(
            insert(tables.event).values(
                project_id=project, stream_seq=1, schema_version="1", type="request.changed", payload={}
            )
        )
    assert change(response)["stream_seq"] == 1


def test_revoked_session_closes_the_stream(live, engine, member_project):
    response = live[1](member_project("one"))
    with engine.begin() as conn:
        revoke(conn, datetime.now(UTC))
    assert frame(response) == ["event: closed", 'data: {"reason":"session_ended"}']
    assert response.read() == b""


def test_membership_removal_closes_the_stream(live, engine, member_project):
    project = member_project("one")
    response = live[1](project)
    with engine.begin() as conn:
        conn.execute(delete(tables.project_member).where(tables.project_member.c.project_id == project))
    assert frame(response) == ["event: closed", 'data: {"reason":"session_ended"}']


def test_stream_requires_project_access(live, make_project):
    bodies = []
    for project in [make_project("other"), "unknown"]:
        response = live[1](project)
        assert response.status == 404
        body = json.loads(response.read())
        assert body.pop("trace_id")
        bodies.append(body)
    assert bodies[0] == bodies[1]


def test_payload_has_metadata_only(live, engine, member_project):
    project = member_project("one")
    emit(engine, project)
    data = change(live[1](project, "?after=0"))
    assert set(data) == {
        "project_id",
        "stream_seq",
        "schema_version",
        "type",
        "payload",
        "attempt_id",
        "generation",
        "policy_epoch",
    }
    assert data["attempt_id"] is None


def test_old_attempt_event_keeps_its_generation(live, engine, member_project):
    project = member_project("one")
    emit(engine, project, attempt_id="old-attempt", generation=2, policy_epoch=3)
    data = change(live[1](project, "?after=0"))
    assert (data["attempt_id"], data["generation"], data["policy_epoch"]) == ("old-attempt", 2, 3)


def test_burst_of_1200_events_is_complete_and_ordered(live, engine, member_project):
    project = member_project("one")
    emit(engine, project, 1200)
    response = live[1](project, "?after=0")
    assert [change(response)["stream_seq"] for _ in range(1200)] == list(range(1, 1201))
    with engine.connect() as conn:
        plan = conn.execute(
            text(
                "EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM event "
                "WHERE project_id=:project AND stream_seq > 0 ORDER BY stream_seq LIMIT 500"
            ),
            {"project": project},
        ).scalar_one()[0]["Plan"]
    assert plan["Node Type"] == "Limit"
    assert plan["Actual Rows"] == 500
    print(
        "EXPLAIN ANALYZE event page:",
        plan["Node Type"],
        plan["Actual Rows"],
        [node["Node Type"] for node in plan.get("Plans", ())],
    )


def test_prune_then_reconnect_requires_resync(live, engine, member_project):
    project = member_project("one")
    now = datetime.now(UTC)
    emit(engine, project, 3, created_at=now - timedelta(days=31))
    with engine.begin() as conn:
        assert prune_events(conn, now=now) == 2
        assert conn.scalars(select(tables.event.c.stream_seq)).all() == [3]
    assert frame(live[1](project, "?after=1")) == ["event: resync", 'data: {"reason":"cursor_expired"}']


def test_closed_clients_release_their_subscription(live, member_project):
    live[0].state.stream_poll_interval = 1
    live[0].state.stream_session_interval = 1
    project = member_project("one")
    responses = [live[1](project) for _ in range(30)]
    assert live[0].state.event_hub.subscriber_count == 30
    for response in responses:
        live[4](response)
    wait_for(lambda: live[0].state.event_hub.subscriber_count == 0)


def test_idle_streams_do_not_hold_database_connections(live, engine, member_project):
    live[0].state.stream_poll_interval = 1
    live[0].state.stream_session_interval = 1
    project = member_project("one")
    responses = [live[1](project) for _ in range(30)]
    assert len(responses) == 30
    pool = live[0].state.engine.pool
    assert pool.size() == 5
    assert pool._max_overflow == 0
    wait_for(lambda: pool.checkedout() == 0)
    assert frame(responses[0]) == [": keep-alive"]


def test_shutdown_ends_open_streams(live, member_project):
    response = live[1](member_project("one"))
    asyncio.run_coroutine_threadsafe(live[2].lifespan.shutdown(), live[3]).result(timeout=1)
    live[2].should_exit = True
    while frame(response):
        pass
    assert live[0].state.event_hub.subscriber_count == 0


def test_reversed_commit_order_loses_nothing(live, engine, member_project):
    project = member_project("one")
    response = live[1](project)
    with engine.connect() as early:
        early.begin()
        early.execute(text("SELECT 1"))
        with ThreadPoolExecutor(1) as workers:
            workers.submit(emit, engine, project, payload={"revision": 1}).result(timeout=1)
        append_event(early, project, "request.changed", {"revision": 2}, actor_id=None)
        early.commit()
    received = [change(response) for _ in range(2)]
    assert [(item["stream_seq"], item["payload"]) for item in received] == [
        (1, {"revision": 1}),
        (2, {"revision": 2}),
    ]


def test_client_cut_while_events_are_written_gets_each_once_in_order(live, engine, member_project):
    project = member_project("one")
    rounds, cuts = 40, 12
    start = threading.Barrier(3, timeout=10)
    reconnected = threading.Event()
    committed, failures = [], []

    def write(name):
        """Bên bắt đầu trước commit sau, trong khi writer kia và client cùng chạy."""
        try:
            start.wait()
            for number in range(rounds):
                if number == rounds // 2:
                    assert reconnected.wait(10)
                with engine.connect() as early, engine.connect() as late:
                    early.begin()
                    early.execute(text("SELECT 1"))
                    for conn, order in ((late, "late"), (early, "early")):
                        label = f"{name}-{number}-{order}"
                        seq = append_event(conn, project, "test", {"label": label}, actor_id=None)
                        conn.commit()
                        committed.append((seq, label))
        except Exception as error:
            failures.append(error)

    writers = [threading.Thread(target=write, args=(name,)) for name in ("a", "b")]
    for writer in writers:
        writer.start()
    total, received, connections = 4 * rounds, [], 0
    start.wait()
    while len(received) < total:
        # Trình duyệt gửi lại số cuối cùng nó đã nhận trọn vẹn.
        response = live[1](
            project, "?after=0", **({"Last-Event-ID": str(received[-1][0])} if received else {})
        )
        connections += 1
        if connections == 3:  # writer chưa được đi quá nửa trước lần nối thứ ba
            assert all(writer.is_alive() for writer in writers)
            reconnected.set()
        for _ in range(min(total // cuts, total - len(received))):
            item = change(response)
            received.append((item["stream_seq"], item["payload"]["label"]))
        live[4](response)
    for writer in writers:
        writer.join(10)
        assert not writer.is_alive()
    assert failures == []
    assert connections >= cuts
    assert [seq for seq, _ in received] == list(range(1, total + 1))
    assert received == sorted(committed)


def test_listen_connection_loss_recovers(live, engine, member_project):
    live[0].state.stream_poll_interval = 5
    project = member_project("one")
    response = live[1](project)
    hub = live[0].state.event_hub
    wait_for(lambda: hub.backend_pid is not None)
    old = hub.backend_pid
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": old})
    wait_for(lambda: hub.backend_pid is not None and hub.backend_pid != old)
    emit(engine, project)
    assert change(response)["stream_seq"] == 1


def test_database_restart_returns_503_then_streams_again(live, engine, member_project, monkeypatch):
    project = member_project("one")
    response = live[1](project)
    original = live[0].state.engine.connect
    broken = threading.Event()
    read_failed = threading.Event()

    def connect():
        if broken.is_set():
            read_failed.set()
            raise OperationalError(None, None, Exception(), connection_invalidated=True)
        return original()

    monkeypatch.setattr(live[0].state.engine, "connect", connect)
    broken.set()
    wait_for(read_failed.is_set)
    opening = live[1](project)
    assert opening.status == 503
    assert json.loads(opening.read())["code"] == "database_unavailable"
    assert frame(response) == [": keep-alive"]
    broken.clear()
    emit(engine, project)
    assert change(response)["stream_seq"] == 1


@pytest.mark.parametrize(
    "error_type,invalidated,statement,status",
    [
        (OperationalError, True, "SELECT 1", 503),
        (InterfaceError, True, "SELECT 1", 503),
        (OperationalError, False, None, 503),
        (OperationalError, False, "SELECT 1", 500),
        (ProgrammingError, False, "SELECT 1", 500),
    ],
)
def test_ordinary_routes_classify_database_errors(live, error_type, invalidated, statement, status):
    def probe():
        raise error_type(statement, None, Exception(), connection_invalidated=invalidated)

    live[0].add_api_route("/api/v1/database-probe", probe)
    response = live[1](path="/api/v1/database-probe")
    assert response.status == status
    body = json.loads(response.read())
    assert body["code"] == ("database_unavailable" if status == 503 else "internal_error")
    assert set(body) == {"code", "message", "trace_id"}


def test_stream_opening_database_failure_is_503(live, member_project, monkeypatch):
    from aegisflow.api import stream

    def read(*args):
        raise InterfaceError("SELECT 1", None, Exception(), connection_invalidated=True)

    monkeypatch.setattr(stream, "_read", read)
    response = live[1](member_project("one"))
    assert response.status == 503
    assert json.loads(response.read())["code"] == "database_unavailable"
    assert live[0].state.event_hub.subscriber_count == 0


@pytest.mark.parametrize("reason", ["cursor_expired", "cursor_ahead"])
def test_open_stream_checks_cursor_on_every_read(live, engine, member_project, reason):
    project = member_project("one")
    emit(engine, project)
    response = live[1](project)
    with engine.begin() as conn:
        if reason == "cursor_expired":
            append_event(conn, project, "changed", {}, actor_id=None)
            conn.execute(delete(tables.event).where(tables.event.c.project_id == project))
        else:
            conn.execute(
                update(tables.stream_counter)
                .where(tables.stream_counter.c.project_id == project)
                .values(last_seq=0)
            )
    assert frame(response) == ["event: resync", f'data: {{"reason":"{reason}"}}']
    assert response.read() == b""


def test_pool_timeout_is_database_unavailable():
    from sqlalchemy.exc import TimeoutError

    from aegisflow.api.errors import database_unavailable

    error = database_unavailable(TimeoutError())
    assert error is not None
    assert (error.status, error.code) == (503, "database_unavailable")
