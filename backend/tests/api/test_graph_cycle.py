from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.orchestration import graph_cycle
from aegisflow.orchestration.code_graph import queue
from aegisflow.runtime.code_graph import GraphError, GraphStore

IMAGE = "sha256:" + "a" * 64


def test_restore_requeues_graphs_and_clears_leases(engine, make_project, bind_repository):
    from aegisflow.admin.restore import requeue_restored_graphs

    project = make_project("graph-restore")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(update(t.code_graph).values(state="building", attempts=2, lease_owner="old"))
        requeue_restored_graphs(conn)
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts, row.lease_owner, row.error_code) == ("queued", 0, None, None)


def test_restore_does_not_queue_disabled_repository(engine, make_project, bind_repository):
    from aegisflow.admin.restore import requeue_restored_graphs

    project = make_project("disabled-restore")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(code_map=False)
        )
        requeue_restored_graphs(conn)
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code) == ("failed", "code_map_disabled")


@pytest.fixture(autouse=True)
def no_docker(monkeypatch):
    monkeypatch.setattr(graph_cycle, "reconcile_boxes", lambda install: None)


def test_retry_and_unavailable(engine, make_project, bind_repository, tmp_path, monkeypatch):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(
        graph_cycle, "image_digest", lambda _image: (_ for _ in ()).throw(GraphError("image_unavailable"))
    )
    cycle = graph_cycle.GraphCycle(engine, tmp_path, "retry", builder=lambda *a, **k: None)
    assert cycle.run(lambda: False)
    with engine.begin() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts, row.error_code) == ("queued", 0, "image_unavailable")
        assert row.retry_at is not None
        conn.execute(update(t.code_graph).values(retry_at=None))
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)

    def failure(*args, **kwargs):
        raise GraphError("build_failed")

    cycle.builder = failure
    assert cycle.run(lambda: False)
    with engine.begin() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts, row.error_code) == ("queued", 1, "build_failed")
        assert row.retry_at is not None
        assert not cycle.run(lambda: False)
        conn.execute(update(t.code_graph).values(retry_at=None))
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts, row.error_code) == ("failed", 2, "build_failed")
    assert not cycle.run(lambda: False)


def test_manual_rebuild_forces_each_attempt(engine, make_project, bind_repository, tmp_path, monkeypatch):
    project = make_project("manual")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "manual")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    calls = []

    def failure(*args, **kwargs):
        calls.append(kwargs.get("force"))
        raise GraphError("build_failed")

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "manual", builder=failure)
    assert cycle.run(lambda: False)
    with engine.begin() as conn:
        conn.execute(update(t.code_graph).values(retry_at=None))
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "failed"
    assert calls == [True, True]


def test_empty_builder_result_has_failure_code(engine, make_project, bind_repository, tmp_path, monkeypatch):
    project = make_project("empty")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    assert graph_cycle.GraphCycle(engine, tmp_path, "empty", builder=lambda *a, **kw: None).run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code) == ("queued", "build_failed")


def test_single_build_takeover_and_fence(engine, make_project, bind_repository, tmp_path, monkeypatch):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    entered, release = Event(), Event()

    def blocked(repo_path, data, identity, commit, **kwargs):
        entered.set()
        assert release.wait(10)
        return GraphStore(data).publish(
            identity, commit, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "single", builder=blocked)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(cycle.run, lambda: False)
        assert entered.wait(5)
        assert not cycle.run(lambda: False)
        with engine.begin() as conn:
            row = conn.execute(select(t.code_graph)).one()
            assert row.state == "building"
            conn.execute(
                update(t.code_graph).values(
                    fence=row.fence + 1,
                    lease_owner="other",
                    lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
                )
            )
        release.set()
        assert future.result(timeout=5)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "building"
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts) == ("ready", 2)


def test_priority_and_fairness_for_live_task_requests(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    first = make_project("first")
    second = make_project("second")
    r1 = bind_repository(first, remote_sha="a" * 40)
    r2 = bind_repository(second, remote_sha="b" * 40)
    request1, request2 = make_request(first), make_request(second)
    with engine.begin() as conn:
        queue(conn, first, r1, "a" * 40, "connected")
        queue(conn, first, r1, "c" * 40, "task", request_id=request1)
        queue(conn, second, r2, "d" * 40, "task", request_id=request2)
        queue(conn, first, r1, "e" * 40, "task", request_id=request1)
        queue(conn, second, r2, "b" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    order = []

    def builder(repo_path, data, identity, commit, **kwargs):
        order.append(commit)
        return GraphStore(data).publish(
            identity, commit, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "fair", builder=builder)
    for _ in range(5):
        assert cycle.run(lambda: False)
    assert set(order[:3]) == {"c" * 40, "d" * 40, "e" * 40}
    assert (order[0] == "d" * 40) != (order[1] == "d" * 40)
    assert set(order[3:]) == {"a" * 40, "b" * 40}


def test_file_published_before_crash_is_reused_on_takeover(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("crash")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    calls = []

    class WorkerDied(BaseException):
        pass

    def builder(repo_path, data, identity, commit, **kwargs):
        existing = GraphStore(data).read(identity, commit)
        if existing:
            return existing[0]
        calls.append(True)
        GraphStore(data).publish(
            identity, commit, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )
        raise WorkerDied

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "crash", builder=builder)
    with pytest.raises(WorkerDied):
        cycle.run(lambda: False)
    with engine.begin() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "building"
        conn.execute(
            update(t.code_graph).values(attempts=2, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    monkeypatch.setattr(
        graph_cycle, "image_digest", lambda _image: (_ for _ in ()).throw(GraphError("image_unavailable"))
    )
    assert cycle.run(lambda: False)
    with engine.begin() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.attempts, row.error_code) == ("queued", 2, "image_unavailable")
        conn.execute(update(t.code_graph).values(retry_at=None))
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "ready"
    assert calls == [True]


def test_disabling_repository_cancels_build(engine, make_project, bind_repository, tmp_path, monkeypatch):
    project = make_project("disabled")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    monkeypatch.setattr(graph_cycle, "HEARTBEAT", 0.05)
    entered = Event()
    cancelled = Event()

    def builder(*args, stop, **kwargs):
        entered.set()
        while not stop():
            cancelled.wait(0.01)
        cancelled.set()
        raise GraphError("build_stopped")

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "off", builder=builder)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(cycle.run, lambda: False)
        assert entered.wait(5)
        with engine.begin() as conn:
            conn.execute(
                update(t.repository_binding).where(t.repository_binding.c.id == repo).values(code_map=False)
            )
        assert cancelled.wait(5)
        assert future.result(timeout=5)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one_or_none() is None


def test_disable_after_build_finishes_preserves_published_file(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("disable-race")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)
    entered, release = Event(), Event()

    def builder(repo_path, data, identity, commit, **kwargs):
        entered.set()
        assert release.wait(10)
        return GraphStore(data).publish(
            identity, commit, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "disable-race", builder=builder)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(cycle.run, lambda: False)
        assert entered.wait(5)
        with engine.begin() as conn:
            conn.execute(
                update(t.repository_binding).where(t.repository_binding.c.id == repo).values(code_map=False)
            )
        release.set()
        assert future.result(timeout=5)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code, row.lease_owner) == ("failed", "code_map_disabled", None)
        assert row.sha256 is not None


def test_uncertain_cleanup_is_reconciled_before_retry(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("cleanup")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(update(t.code_graph).values(error_code="cleanup_failed", attempts=1))
    called = []

    def uncertain(install):
        raise GraphError("cleanup_failed")

    monkeypatch.setattr(graph_cycle, "reconcile_boxes", uncertain)
    cycle = graph_cycle.GraphCycle(engine, tmp_path, "cleanup", builder=lambda *a, **k: called.append(True))
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code, row.attempts) == ("queued", "cleanup_failed", 1)
        assert row.retry_at is not None
    assert called == []


def test_missing_commit_is_terminal_on_first_attempt(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    import subprocess

    from aegisflow.runtime.code_graph import export_snapshot

    project = make_project("missing-commit")
    clone = tmp_path / "missing-repo"
    clone.mkdir()
    subprocess.run(["git", "init", "--bare", "--quiet", str(clone)], check=True)
    repo = bind_repository(project, remote_sha="a" * 40, clone_path=str(clone))
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "task")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)

    def missing(repo_path, data, identity, sha, **kwargs):
        export_snapshot(repo_path, sha, data / "export")

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "missing", builder=missing)
    assert cycle.run(lambda: False)
    with engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.state, row.error_code, row.attempts) == ("failed", "commit_missing", 1)
    assert not cycle.run(lambda: False)


@pytest.mark.parametrize("image", [None, "unavailable", "aegisflow-graph:ci-images", "sha256:" + "g" * 64])
def test_invalid_graph_images_are_unavailable(image):
    with pytest.raises(GraphError, match="image_unavailable"):
        graph_cycle.image_digest(image)


def test_unknown_image_digest_is_unavailable(monkeypatch):
    from subprocess import CompletedProcess

    monkeypatch.setattr(graph_cycle.subprocess, "run", lambda *args, **kwargs: CompletedProcess(args, 1, b""))
    with pytest.raises(GraphError, match="image_unavailable"):
        graph_cycle.image_digest(IMAGE)


def test_graph_cycle_builds_from_bound_clone(engine, make_project, bind_repository, tmp_path, monkeypatch):
    import runpy
    from pathlib import Path

    from aegisflow.runtime.code_graph import export_snapshot

    project = make_project("bound-clone")
    clone = tmp_path / "different-clone"
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "runtime" / "test_code_graph_docker.py"))
    commit = helpers["git_fixture"](clone)
    repo = bind_repository(project, remote_sha=commit, clone_path=str(clone))
    with engine.begin() as conn:
        queue(conn, project, repo, commit, "task")
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)

    def builder(repo_path, data, identity, sha, **kwargs):
        export_snapshot(repo_path, sha, data / "export")
        return GraphStore(data).publish(
            identity, sha, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )

    assert graph_cycle.GraphCycle(engine, tmp_path, "clone", builder=builder).run(lambda: False)
    with engine.connect() as conn:
        assert conn.scalar(select(t.code_graph.c.state)) == "ready"


@pytest.mark.parametrize("ended", ["merged", "cancelled"])
def test_drop_unbuilt_task_graph_of_ended_request_before_pick(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch, ended
):
    from aegisflow.delivery.git import commit_tree, keep, run_git
    from tests.runtime.test_code_graph_docker import git_fixture

    clone = tmp_path / "clone"
    base = git_fixture(clone)
    tree = run_git(clone, "rev-parse", base + "^{tree}").decode().strip()
    commit = commit_tree(clone, tree, base, message="ended task", at=datetime.now(UTC))
    project = make_project("ended-task-graph")
    repository = bind_repository(project, remote_sha=base, clone_path=str(clone))
    request = make_request(project, base_sha=base)
    with engine.begin() as conn:
        queue(conn, project, repository, commit, "task", request_id=request)
        conn.execute(update(t.request).where(t.request.c.id == request).values(status=ended))
    keep(clone, f"refs/aegisflow/code-graphs/{commit}", commit)
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _: IMAGE)
    cycle = graph_cycle.GraphCycle(
        engine, tmp_path, "ended-task", builder=lambda *a, **k: pytest.fail("ended request must not build")
    )
    assert not cycle.run(lambda: False)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph)).all() == []
    assert run_git(clone, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""


@pytest.mark.parametrize("kept", ["live-link", "live-base", "live-head", "default-tip", "built", "manual"])
def test_drop_ended_task_graph_keeps_needed_or_built_rows(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch, kept
):
    project = make_project("keep-task-graph")
    commit, base = "b" * 40, "a" * 40
    repository = bind_repository(project, remote_sha=commit if kept == "default-tip" else base)
    request = make_request(project, base_sha=base)
    live = make_request(project, base_sha=commit if kept == "live-base" else base)
    with engine.begin() as conn:
        queue(conn, project, repository, commit, "task", request_id=request)
        if kept == "live-link":
            queue(conn, project, repository, commit, "task", request_id=live)
        if kept == "live-head":
            conn.execute(update(t.request).where(t.request.c.id == live).values(head_sha=commit))
        if kept == "manual":
            conn.execute(update(t.code_graph).values(reason="manual"))
        if kept == "built":
            conn.execute(update(t.code_graph).values(sha256="c" * 64))
        conn.execute(update(t.request).where(t.request.c.id == request).values(status="cancelled"))
    monkeypatch.setattr(
        graph_cycle, "image_digest", lambda _: (_ for _ in ()).throw(GraphError("image_unavailable"))
    )
    assert graph_cycle.GraphCycle(engine, tmp_path, "keep-task").run(lambda: False)
    with engine.connect() as conn:
        assert conn.scalar(select(t.code_graph.c.commit_sha)) == commit


def test_ended_task_graph_reconciles_uncertain_box_then_drops_without_build(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    project = make_project("ended-uncertain-graph")
    repository = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repository, "b" * 40, "task", request_id=request)
        conn.execute(update(t.code_graph).values(error_code="cleanup_failed", attempts=1))
        conn.execute(update(t.request).where(t.request.c.id == request).values(status="cancelled"))
    reconciled = []

    def reconcile(install):
        with engine.connect() as conn:
            assert conn.scalar(select(t.code_graph.c.state)) == "building"
        reconciled.append(install)

    monkeypatch.setattr(graph_cycle, "reconcile_boxes", reconcile)
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _: IMAGE)
    cycle = graph_cycle.GraphCycle(
        engine,
        tmp_path,
        "ended-uncertain",
        builder=lambda *a, **k: pytest.fail("ended uncertain task must not build"),
    )
    assert cycle.run(lambda: False)
    assert reconciled == ["ended-uncertain"]
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph)).all() == []
