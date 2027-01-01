from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import delete, event, func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.orchestration.code_graph import discover, graph_identity, queue, state
from aegisflow.runtime.code_graph import GraphStore


def test_discover_and_new_base_are_deduplicated(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        assert discover(conn)
        assert not discover(conn)
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        queue(conn, project, repo, "b" * 40, "base_moved")
        rows = conn.execute(select(t.code_graph.c.commit_sha, t.code_graph.c.reason)).all()
        assert rows == [("b" * 40, "base_moved")]


@pytest.mark.parametrize("reason", ["connected", "base_moved", "task", "manual"])
def test_two_workers_queue_once(engine, make_project, bind_repository, reason):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)

    def worker():
        with engine.begin() as conn:
            queue(conn, project, repo, "a" * 40, reason)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: worker(), range(2)))
    with engine.connect() as conn:
        assert len(conn.execute(select(t.code_graph)).all()) == 1


def test_queue_rolls_back_with_fact(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        transaction.rollback()
    with engine.connect() as conn:
        assert conn.scalar(select(t.repository_binding.c.remote_sha)) == "a" * 40
        assert conn.execute(select(t.code_graph)).all() == []


@pytest.mark.parametrize("reason,observed", [("task", False), ("base_moved", True)])
def test_disable_racing_queue_leaves_no_queued_rows(engine, make_project, bind_repository, reason, observed):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    inserting = Event()

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO code_graph") or (
            observed and statement.startswith("SELECT ") and "FOR UPDATE" in statement
        ):
            inserting.set()

    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        with engine.connect() as conn, ThreadPoolExecutor(max_workers=1) as pool:
            transaction = conn.begin()
            conn.execute(
                select(t.repository_binding).where(t.repository_binding.c.id == repo).with_for_update()
            )
            inserting.clear()

            def worker():
                with engine.begin() as worker_conn:
                    queue(worker_conn, project, repo, "b" * 40, reason, observed_default=observed)

            future = pool.submit(worker)
            assert inserting.wait(5)
            conn.execute(
                update(t.repository_binding).where(t.repository_binding.c.id == repo).values(code_map=False)
            )
            conn.execute(
                delete(t.code_graph).where(
                    t.code_graph.c.project_id == project, t.code_graph.c.state == "queued"
                )
            )
            transaction.commit()
            future.result(timeout=5)
        with engine.connect() as conn:
            assert conn.execute(select(t.code_graph)).all() == []
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)


def test_state_missing_corrupt_off_and_project_scope(engine, make_project, bind_repository, tmp_path):
    project, other = make_project("one"), make_project("two")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        assert state(conn, tmp_path, project, repo, "a" * 40)["state"] == "queued"
        assert state(conn, tmp_path, project, repo, "b" * 40)["state"] == "none"
        for status in ("building", "failed"):
            conn.execute(update(t.code_graph).values(state=status, error_code="test_code"))
            result = state(conn, tmp_path, project, repo, "a" * 40)
            assert (result["state"], result["errorCode"]) == (status, "test_code")
        with pytest.raises(LookupError):
            state(conn, tmp_path, other, repo, "a" * 40)
        conn.execute(update(t.code_graph).values(state="ready"))
        result = state(conn, tmp_path, project, repo, "a" * 40)
        assert (result["state"], result["errorCode"]) == ("queued", "graph_missing")
        assert state(conn, tmp_path, project, repo, "a" * 40) == result
        store = GraphStore(tmp_path)
        path = store.path(graph_identity(project, repo), "a" * 40)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"bad")
        conn.execute(update(t.code_graph).values(state="ready"))
        result = state(conn, tmp_path, project, repo, "a" * 40)
        assert (result["state"], result["errorCode"]) == ("queued", "graph_corrupt")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(code_map=False)
        )
        assert state(conn, tmp_path, project, repo, "a" * 40)["state"] == "off"
        queue(conn, project, repo, "b" * 40, "task")
        assert len(conn.execute(select(t.code_graph)).all()) == 1
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(code_map=True, status="archived", archived_at=func.now())
        )
        assert state(conn, tmp_path, project, repo, "a" * 40)["state"] == "off"


def test_manual_requeue_and_task_preserved(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "b" * 40, "task")
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph)
            .where(t.code_graph.c.commit_sha == "a" * 40)
            .values(state="failed", attempts=2)
        )
        queue(conn, project, repo, "a" * 40, "manual")
        rows = conn.execute(
            select(t.code_graph.c.reason, t.code_graph.c.state, t.code_graph.c.attempts).order_by(
                t.code_graph.c.commit_sha
            )
        ).all()
        assert rows == [("manual", "queued", 0), ("task", "queued", 0)]


def test_switch_and_rebuild_are_scoped_idempotent_commands(
    client, signed_in, member_project, bind_repository, engine
):
    project, other = member_project("one"), member_project("two")
    repo = bind_repository(project, remote_sha="a" * 40)
    path = f"/api/v1/projects/{project}/repositories/{repo}"
    view = client.get(path).json()
    headers = signed_in | {"If-Match": view["etag"], "Idempotency-Key": "rebuild"}
    response = client.post(
        path + "/code-map/rebuild", headers=headers, json={"revision": view["data"]["revision"]}
    )
    assert response.status_code == 200
    assert (
        client.post(
            path + "/code-map/rebuild", headers=headers, json={"revision": view["data"]["revision"]}
        ).json()
        == response.json()
    )
    assert client.get(path).json()["codeMap"]["state"] == "queued"
    denied = client.post(
        f"/api/v1/projects/{other}/repositories/{repo}/code-map/rebuild",
        headers=headers,
        json={"revision": view["data"]["revision"]},
    )
    assert denied.status_code == 404
    headers = signed_in | {"If-Match": view["etag"], "Idempotency-Key": "off"}
    disabled = client.post(
        path + "/code-map", headers=headers, json={"revision": view["data"]["revision"], "enabled": False}
    )
    assert disabled.status_code == 200
    assert client.get(path).json()["codeMap"]["state"] == "off"
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph)).all() == []
    view = client.get(path).json()
    enabled = client.post(
        path + "/code-map",
        headers=signed_in | {"If-Match": view["etag"], "Idempotency-Key": "on"},
        json={"revision": view["data"]["revision"], "enabled": True},
    )
    assert enabled.status_code == 200
    assert client.get(path).json()["codeMap"]["state"] == "queued"


def test_task_claims_existing_default_graph(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        queue(conn, project, repo, "a" * 40, "task")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        assert conn.execute(
            select(t.code_graph.c.commit_sha, t.code_graph.c.reason).order_by(t.code_graph.c.commit_sha)
        ).all() == [("a" * 40, "task"), ("b" * 40, "base_moved")]


def test_ready_file_and_task_base(engine, make_project, make_request, bind_repository, tmp_path):
    from aegisflow.orchestration.code_graph import task_base

    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    store = GraphStore(tmp_path)
    metadata = store.publish(
        graph_identity(project, repo),
        "a" * 40,
        b'{"nodes":[],"links":[]}',
        image="sha256:" + "b" * 64,
        files=3,
        duration=1,
    )
    assert metadata.omitted is not None
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(base_sha="b" * 40))
        conn.execute(
            insert(t.task).values(
                project_id=project,
                request_id=request,
                id="task",
                key="TASK-1",
                title="Task",
                status="planned",
                revision=1,
                token_estimate=1,
            )
        )
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph).values(
                state="ready",
                sha256=metadata.sha256,
                size_bytes=metadata.size_bytes,
                code_files=metadata.code_files,
                omitted=metadata.omitted.model_dump(),
                ready_at=t.code_graph.c.created_at,
            )
        )
        result = task_base(conn, tmp_path, project, request, "task", "a" * 40)
        assert result["state"] == "ready"
        assert result["commit"] == "a" * 40
        assert result["codeFiles"] == 3
        assert result["filesLeftOut"] == 0
        assert result["age"] is not None


def test_ready_state_checks_header_without_reading_body(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("header")
    repo = bind_repository(project, remote_sha="a" * 40)
    identity = graph_identity(project, repo)
    store = GraphStore(tmp_path)
    metadata = store.publish(
        identity, "a" * 40, b'{"nodes":[],"links":[]}', image="sha256:" + "b" * 64, files=3, duration=1
    )
    assert metadata.omitted is not None
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph).values(
                state="ready",
                sha256=metadata.sha256,
                size_bytes=metadata.size_bytes,
                code_files=3,
                omitted=metadata.omitted.model_dump(),
            )
        )
        monkeypatch.setattr(GraphStore, "read", lambda *args: pytest.fail("state read the graph body"))
        assert state(conn, tmp_path, project, repo, "a" * 40)["state"] == "ready"


def test_query_corruption_requeues_ready_graph_once(engine, make_project, bind_repository):
    from aegisflow.orchestration.code_graph import requeue_corrupt

    project = make_project("corrupt")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(update(t.code_graph).values(state="ready"))
        assert requeue_corrupt(conn, project, repo, "a" * 40)
        assert not requeue_corrupt(conn, project, repo, "a" * 40)
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code) == ("queued", "graph_corrupt")


@pytest.mark.parametrize("damage", ["size", "header", "missing"])
def test_ready_state_checks_header_and_size(engine, make_project, bind_repository, tmp_path, damage):
    project = make_project("damage")
    repo = bind_repository(project, remote_sha="a" * 40)
    identity = graph_identity(project, repo)
    store = GraphStore(tmp_path)
    metadata = store.publish(
        identity, "a" * 40, b'{"nodes":[],"links":[]}', image="sha256:" + "b" * 64, files=1, duration=1
    )
    path = store.path(identity, "a" * 40)
    if damage == "size":
        with path.open("ab") as stream:
            stream.write(b"x")
    elif damage == "header":
        raw = path.read_bytes()
        path.write_bytes(raw.replace(metadata.sha256.encode(), b"f" * 64, 1))
    else:
        path.unlink()
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph).values(state="ready", sha256=metadata.sha256, size_bytes=metadata.size_bytes)
        )
        result = state(conn, tmp_path, project, repo, "a" * 40)
        assert (result["state"], result["errorCode"]) == (
            "queued",
            "graph_missing" if damage == "missing" else "graph_corrupt",
        )


def test_state_reads_only_header_bytes(engine, make_project, bind_repository, tmp_path, monkeypatch):
    import os

    project = make_project("count-bytes")
    repo = bind_repository(project, remote_sha="a" * 40)
    store = GraphStore(tmp_path)
    metadata = store.publish(
        graph_identity(project, repo),
        "a" * 40,
        b'{"nodes":[],"links":[]}' + b" " * (2 * 1024 * 1024),
        image="sha256:" + "b" * 64,
        files=1,
        duration=1,
    )
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph).values(state="ready", sha256=metadata.sha256, size_bytes=metadata.size_bytes)
        )
        fdopen = os.fdopen
        counts = []

        class Counted:
            def __init__(self, raw):
                self.raw = raw

            def __enter__(self):
                self.raw.__enter__()
                return self

            def __exit__(self, *args):
                return self.raw.__exit__(*args)

            def __getattr__(self, name):
                return getattr(self.raw, name)

            def readline(self, size=-1):
                data = self.raw.readline(size)
                counts.append(len(data))
                return data

            def read(self, size=-1):
                data = self.raw.read(size)
                counts.append(len(data))
                return data

        def counted(fd, mode="r", buffering=-1, *args, **kwargs):
            assert buffering == 0, "buffering could read beyond header"
            return Counted(fdopen(fd, mode, buffering, *args, **kwargs))

        monkeypatch.setattr(os, "fdopen", counted)
        assert state(conn, tmp_path, project, repo, "a" * 40)["state"] == "ready"
        assert counts and sum(counts) <= 8192


def test_repository_graph_shows_previous_default_graph_and_actual_build_time(
    engine, make_project, bind_repository, tmp_path
):
    from aegisflow.orchestration.code_graph import repository_state

    project = make_project("graph-display")
    repo = bind_repository(project, remote_sha="a" * 40)
    store = GraphStore(tmp_path)
    metadata = store.publish(
        graph_identity(project, repo),
        "a" * 40,
        b'{"nodes":[],"links":[]}',
        image="sha256:" + "b" * 64,
        files=42,
        duration=1,
    )
    assert metadata.omitted is not None
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.code_graph)
            .where(t.code_graph.c.commit_sha == "a" * 40)
            .values(
                state="ready",
                sha256=metadata.sha256,
                size_bytes=metadata.size_bytes,
                code_files=42,
                omitted=metadata.omitted.model_dump(),
                ready_at=func.now(),
            )
        )
        built_at = conn.scalar(select(t.code_graph.c.ready_at).where(t.code_graph.c.commit_sha == "a" * 40))
        assert built_at is not None
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        display = repository_state(conn, tmp_path, project, repo, "b" * 40)
        assert display["state"] == "queued"
        assert display["behind"] is True
        assert display["commit"] == "a" * 40
        assert display["builtAt"] == built_at.isoformat()
        assert display["codeFiles"] == 42
        assert state(conn, tmp_path, project, repo, "b" * 40)["commit"] == "b" * 40
        conn.execute(
            update(t.code_graph).where(t.code_graph.c.commit_sha == "b" * 40).values(state="building")
        )
        assert repository_state(conn, tmp_path, project, repo, "b" * 40)["behind"] is False


def test_repository_view_exposes_writer_permission(
    client, signed_in, member_project, bind_repository, engine, owner
):
    project = member_project("graph-read-only")
    repo = bind_repository(project, remote_sha="a" * 40)
    path = f"/api/v1/projects/{project}/repositories/{repo}"
    view = client.get(path).json()
    assert view["canWrite"] is True
    with engine.begin() as conn:
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    assert client.get(path).json()["canWrite"] is False
    response = client.post(
        path + "/code-map/rebuild",
        headers=signed_in | {"If-Match": view["etag"], "Idempotency-Key": "read-only"},
        json={"revision": view["data"]["revision"]},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "owner_required"
