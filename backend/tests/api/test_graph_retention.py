from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from sqlalchemy import delete, insert, select, text, update

from aegisflow.admin.graph_retention import collect_graphs
from aegisflow.db import tables as t
from aegisflow.orchestration.code_graph import graph_identity, queue
from aegisflow.runtime import code_graph
from aegisflow.runtime.code_graph import GraphStore, graph_access
from tests.api.test_schema import scratch  # noqa: F401

IMAGE = "sha256:" + "a" * 64
NOW = datetime(2026, 12, 30, tzinfo=UTC)


def put(engine, data, project, repo, commit, *, default=None, state="ready", reason="manual"):
    with engine.begin() as conn:
        conn.execute(
            insert(t.code_graph).values(
                project_id=project,
                repository_id=repo,
                commit_sha=commit,
                reason=reason,
                state=state,
                default_seen_at=default,
            )
        )
    return GraphStore(data).publish(
        graph_identity(project, repo),
        commit,
        b'{"nodes":[],"links":[]}',
        image=IMAGE,
        files=1,
        duration=1,
    )


def test_retention_keeps_current_three_defaults_and_all_open_request_commits(
    engine, make_project, make_request, bind_repository, tmp_path
):
    project, other = make_project("first"), make_project("second")
    base = "1" * 40
    repo = bind_repository(project, remote_sha=base)
    other_repo = bind_repository(other, remote_sha="e" * 40)
    request = make_request(project, base_sha="7" * 40, head_sha="8" * 40)
    done = make_request(project, status="cancelled")
    commits = [str(n) * 40 for n in range(1, 10)]
    for i, commit in enumerate(commits):
        put(engine, tmp_path, project, repo, commit, default=NOW + timedelta(seconds=i) if i < 5 else None)
    put(engine, tmp_path, other, other_repo, "e" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.code_graph_request),
            [
                dict(project_id=project, repository_id=repo, commit_sha="6" * 40, request_id=request),
                dict(project_id=project, repository_id=repo, commit_sha="9" * 40, request_id=done),
            ],
        )
    assert collect_graphs(engine, tmp_path) == 2
    with engine.connect() as conn:
        left = set(conn.execute(select(t.code_graph.c.project_id, t.code_graph.c.commit_sha)).all())
    assert left == {
        (project, c) for c in ("1" * 40, "3" * 40, "4" * 40, "5" * 40, "6" * 40, "7" * 40, "8" * 40)
    } | {(other, "e" * 40)}
    store = GraphStore(tmp_path)
    assert store.read(graph_identity(project, repo), "2" * 40) is None
    assert store.read(graph_identity(project, repo), "9" * 40) is None
    assert store.read(graph_identity(other, other_repo), "e" * 40) is not None
    assert collect_graphs(engine, tmp_path) == 0


def test_queue_tracks_request_and_default_even_when_reason_changes(
    engine, make_project, make_request, bind_repository
):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "task", request_id=request)
        queue(conn, project, repo, "a" * 40, "task", request_id=request)
        queue(conn, project, repo, "a" * 40, "connected")
        row = conn.execute(select(t.code_graph)).one()
        assert row.reason == "task" and row.default_seen_at is not None
        assert conn.execute(select(t.code_graph_request.c.request_id)).all() == [(request,)]


def test_task_commit_does_not_cancel_requested_rebuild(engine, make_project, make_request, bind_repository):
    project = make_project("manual-task")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "manual")
        queue(conn, project, repo, "a" * 40, "task", request_id=request)
        assert conn.execute(select(t.code_graph.c.reason)).scalar_one() == "manual"
        assert conn.execute(select(t.code_graph_request.c.request_id)).all() == [(request,)]


def test_new_default_discards_old_manual_queue_but_keeps_task_queue(
    engine, make_project, make_request, bind_repository
):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        queue(conn, project, repo, "a" * 40, "manual")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        assert conn.execute(select(t.code_graph.c.commit_sha)).all() == [("b" * 40,)]
        queue(conn, project, repo, "b" * 40, "task", request_id=request)
        queue(conn, project, repo, "b" * 40, "manual")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="c" * 40)
        )
        queue(conn, project, repo, "c" * 40, "base_moved")
        assert set(conn.scalars(select(t.code_graph.c.commit_sha))) == {"b" * 40, "c" * 40}


def test_new_default_keeps_queued_base_of_open_request(engine, make_project, make_request, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        assert set(conn.scalars(select(t.code_graph.c.commit_sha))) == {"a" * 40, "b" * 40}


def test_new_default_retains_previous_built_map_when_manual_rebuild_is_cancelled(
    engine, make_project, bind_repository, tmp_path
):
    project = make_project("previous-default")
    repo = bind_repository(project, remote_sha="a" * 40)
    metadata = put(engine, tmp_path, project, repo, "a" * 40, default=NOW, reason="connected")
    with engine.begin() as conn:
        conn.execute(update(t.code_graph).values(sha256=metadata.sha256))
        queue(conn, project, repo, "a" * 40, "manual")
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        rows = dict(conn.execute(select(t.code_graph.c.commit_sha, t.code_graph.c.state)).all())
        assert rows == {"a" * 40: "ready", "b" * 40: "queued"}
    collect_graphs(engine, tmp_path)
    assert GraphStore(tmp_path).read(graph_identity(project, repo), "a" * 40) is not None


def test_retention_never_deletes_an_in_use_file(engine, make_project, bind_repository, tmp_path):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, tmp_path, project, repo, "b" * 40)
    store = GraphStore(tmp_path)
    with graph_access(tmp_path):
        assert collect_graphs(engine, tmp_path) == 0
        assert store.read(graph_identity(project, repo), "b" * 40) is not None
    assert collect_graphs(engine, tmp_path) == 1
    assert store.read(graph_identity(project, repo), "b" * 40) is None


def test_retention_keeps_orphan_files_for_live_base_and_open_request(
    engine, make_project, make_request, bind_repository, tmp_path
):
    project = make_project("orphan")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project, base_sha="b" * 40)
    store = GraphStore(tmp_path)
    for commit in ("a" * 40, "b" * 40, "c" * 40):
        store.publish(
            graph_identity(project, repo),
            commit,
            b'{"nodes":[],"links":[]}',
            image=IMAGE,
            files=1,
            duration=1,
        )
    collect_graphs(engine, tmp_path)
    assert store.read(graph_identity(project, repo), "a" * 40) is not None
    assert store.read(graph_identity(project, repo), "b" * 40) is not None
    assert store.read(graph_identity(project, repo), "c" * 40) is None
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(status="cancelled"))
    collect_graphs(engine, tmp_path)
    assert store.read(graph_identity(project, repo), "b" * 40) is None


def test_failed_file_cleanup_leaves_orphan_for_retry(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    import pytest

    from aegisflow.admin import graph_retention

    project = make_project("retry")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, tmp_path, project, repo, "b" * 40)
    original = graph_retention._remove_files
    monkeypatch.setattr(graph_retention, "_remove_files", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        collect_graphs(engine, tmp_path)
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.commit_sha)).all() == []
    path = GraphStore(tmp_path).path(graph_identity(project, repo), "b" * 40)
    assert path.exists()
    monkeypatch.setattr(graph_retention, "_remove_files", original)
    assert collect_graphs(engine, tmp_path) == 0
    assert not path.exists()


def test_stage_queue_does_not_wait_for_file_cleanup(
    engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from aegisflow.admin import graph_retention

    project = make_project("stage")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    put(engine, tmp_path, project, repo, "b" * 40)
    entered, release = Event(), Event()
    original = graph_retention._remove_files

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        original(*args, **kwargs)

    monkeypatch.setattr(graph_retention, "_remove_files", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cleaning = pool.submit(collect_graphs, engine, tmp_path)
        assert entered.wait(5)

        def stage():
            with engine.begin() as conn:
                queue(conn, project, repo, "b" * 40, "task", request_id=request)

        try:
            pool.submit(stage).result(timeout=3)
        finally:
            release.set()
        assert cleaning.result(timeout=5) == 1
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "queued"


def test_retention_does_not_follow_store_symlinks(engine, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / ("a" * 40 + ".graph")
    sentinel.write_text("untouched")
    root = tmp_path / "data" / "code-graphs"
    root.mkdir(parents=True)
    (root / ("b" * 64)).symlink_to(outside, target_is_directory=True)
    inner = root / ("c" * 64)
    inner.mkdir()
    link = inner / ("d" * 40 + ".graph")
    link.symlink_to(sentinel)
    partial = inner / ".graph-abcdefgh.tmp"
    partial.write_text("temporary")
    foreign = inner / ".graph-settings"
    foreign.write_text("foreign")
    collect_graphs(engine, tmp_path / "data")
    assert sentinel.read_text() == "untouched"
    assert not link.is_symlink()
    assert not partial.exists()
    assert foreign.read_text() == "foreign"


def test_query_holds_file_lock_until_the_box_finishes(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("one")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, tmp_path, project, repo, "b" * 40)
    entered, release = Event(), Event()
    monkeypatch.setattr(code_graph, "_check_image", lambda *args: None)
    monkeypatch.setattr(code_graph, "export_snapshot", lambda *args: None)

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return 0, b"", False

    monkeypatch.setattr(code_graph, "_run_box", blocked)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(
            code_graph.query,
            tmp_path,
            tmp_path,
            graph_identity(project, repo),
            "b" * 40,
            "def",
            "x",
            install="test",
        )
        assert entered.wait(5)
        assert collect_graphs(engine, tmp_path) == 0
        assert GraphStore(tmp_path).path(graph_identity(project, repo), "b" * 40).exists()
        release.set()
        future.result(timeout=5)
    assert collect_graphs(engine, tmp_path) == 1


def test_state_file_read_is_not_unlinked_while_in_progress(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    project = make_project("reader")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, tmp_path, project, repo, "b" * 40)
    entered, release = Event(), Event()
    parse = code_graph._graph

    def blocked(raw):
        entered.set()
        assert release.wait(10)
        return parse(raw)

    monkeypatch.setattr(code_graph, "_graph", blocked)
    store = GraphStore(tmp_path)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(store.read, graph_identity(project, repo), "b" * 40)
        assert entered.wait(5)
        assert collect_graphs(engine, tmp_path) == 0
        assert store.path(graph_identity(project, repo), "b" * 40).exists()
        release.set()
        assert future.result(timeout=5) is not None
    assert collect_graphs(engine, tmp_path) == 1


def test_archived_and_removed_repository_files_are_collected(engine, make_project, bind_repository, tmp_path):
    project, other = make_project("one"), make_project("two")
    repo = bind_repository(project, remote_sha="a" * 40)
    other_repo = bind_repository(other, remote_sha="b" * 40)
    put(engine, tmp_path, project, repo, "a" * 40)
    put(engine, tmp_path, other, other_repo, "b" * 40)
    store = GraphStore(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(archived_at=NOW, status="archived")
        )
    assert collect_graphs(engine, tmp_path, archived_only=True) == 1
    assert store.read(graph_identity(project, repo), "a" * 40) is None
    assert store.read(graph_identity(other, other_repo), "b" * 40) is not None
    with engine.begin() as conn:
        conn.execute(delete(t.repository_binding).where(t.repository_binding.c.id == other_repo))
    collect_graphs(engine, tmp_path, archived_only=True)
    assert store.read(graph_identity(other, other_repo), "b" * 40) is None


def test_archive_command_removes_rows_and_defers_in_use_files(
    client, signed_in, member_project, bind_repository, engine, settings
):
    from aegisflow.db.engine import etag_of

    project = member_project("archive")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, settings.data_dir, project, repo, "a" * 40)
    store = GraphStore(settings.data_dir)
    path = store.path(graph_identity(project, repo), "a" * 40)
    with graph_access(settings.data_dir):
        response = client.post(
            f"/api/v1/projects/{project}/repositories/{repo}/archive",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)},
        )
        assert response.status_code == 200
        assert path.exists()
        with engine.connect() as conn:
            assert conn.execute(select(t.code_graph)).all() == []
    collect_graphs(engine, settings.data_dir, archived_only=True)
    assert not path.exists()


def test_archive_command_does_not_collect_another_project(
    client, signed_in, member_project, make_project, bind_repository, engine, settings
):
    from aegisflow.db.engine import etag_of

    project, other = member_project("one"), make_project("two")
    repo = bind_repository(project, remote_sha="a" * 40)
    other_repo = bind_repository(other, remote_sha="b" * 40)
    put(engine, settings.data_dir, project, repo, "a" * 40)
    put(engine, settings.data_dir, other, other_repo, "b" * 40)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == other_repo)
            .values(archived_at=NOW, status="archived")
        )
    response = client.post(
        f"/api/v1/projects/{project}/repositories/{repo}/archive",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 200
    store = GraphStore(settings.data_dir)
    assert store.read(graph_identity(project, repo), "a" * 40) is None
    assert store.read(graph_identity(other, other_repo), "b" * 40) is not None
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.project_id)).all() == [(other,)]


def test_switch_preserves_existing_default_file_and_requeues_on_enable(
    client, signed_in, member_project, bind_repository, engine, settings
):
    project = member_project("switch")
    repo = bind_repository(project, remote_sha="a" * 40)
    metadata = put(engine, settings.data_dir, project, repo, "a" * 40, default=NOW)
    with engine.begin() as conn:
        conn.execute(update(t.code_graph).values(sha256=metadata.sha256))
        queue(conn, project, repo, "a" * 40, "manual")
    path = f"/api/v1/projects/{project}/repositories/{repo}"
    view = client.get(path).json()
    response = client.post(
        path + "/code-map",
        json={"revision": view["data"]["revision"], "enabled": False},
        headers=signed_in | {"Idempotency-Key": "off-map", "If-Match": view["etag"]},
    )
    assert response.status_code == 200
    assert client.get(path).json()["codeMap"]["state"] == "off"
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "failed"
    collect_graphs(engine, settings.data_dir)
    assert GraphStore(settings.data_dir).read(graph_identity(project, repo), "a" * 40) is not None
    view = client.get(path).json()
    response = client.post(
        path + "/code-map",
        json={"revision": view["data"]["revision"], "enabled": True},
        headers=signed_in | {"Idempotency-Key": "on-map", "If-Match": view["etag"]},
    )
    assert response.status_code == 200
    assert client.get(path).json()["codeMap"]["state"] == "queued"


def test_switch_restores_pending_commit_of_open_request(
    client, signed_in, member_project, make_request, bind_repository, engine
):
    project = member_project("pending")
    repo = bind_repository(project, remote_sha="a" * 40)
    request = make_request(project)
    with engine.begin() as conn:
        queue(conn, project, repo, "b" * 40, "task", request_id=request)
    path = f"/api/v1/projects/{project}/repositories/{repo}"
    view = client.get(path).json()
    assert (
        client.post(
            path + "/code-map",
            json={"revision": view["data"]["revision"], "enabled": False},
            headers=signed_in | {"Idempotency-Key": "pending-off", "If-Match": view["etag"]},
        ).status_code
        == 200
    )
    with engine.connect() as conn:
        assert conn.execute(select(t.code_graph.c.state)).scalar_one() == "failed"
    view = client.get(path).json()
    assert (
        client.post(
            path + "/code-map",
            json={"revision": view["data"]["revision"], "enabled": True},
            headers=signed_in | {"Idempotency-Key": "pending-on", "If-Match": view["etag"]},
        ).status_code
        == 200
    )
    with engine.connect() as conn:
        rows = set(conn.execute(select(t.code_graph.c.commit_sha, t.code_graph.c.state)).all())
    assert rows == {("a" * 40, "queued"), ("b" * 40, "queued")}


def test_fake_builder_keeps_file_until_build_ends(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):
    from aegisflow.orchestration import graph_cycle

    project = make_project("build")
    repo = bind_repository(project, remote_sha="a" * 40)
    put(engine, tmp_path, project, repo, "b" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    entered, release = Event(), Event()
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: IMAGE)

    def builder(repo_path, data_dir, identity, commit, **kwargs):
        entered.set()
        assert release.wait(10)
        return GraphStore(data_dir).publish(
            identity, commit, b'{"nodes":[],"links":[]}', image=IMAGE, files=1, duration=1
        )

    cycle = graph_cycle.GraphCycle(engine, tmp_path, "retention-build", builder=builder)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(cycle.run, lambda: False)
        assert entered.wait(5)
        assert collect_graphs(engine, tmp_path) == 0
        assert GraphStore(tmp_path).path(graph_identity(project, repo), "b" * 40).exists()
        release.set()
        assert future.result(timeout=5)
    assert collect_graphs(engine, tmp_path) == 1


def test_real_backup_restore_requeues_graph_without_copying_files(scratch, settings, tmp_path):  # noqa: F811
    from aegisflow.admin.backup import create_backup
    from aegisflow.admin.restore import restore
    from aegisflow.db.migrate import migrate

    engine = scratch()
    with engine.begin() as conn:
        migrate(conn)
    assert engine.url.database != "aegisflow_test", "restore must use an isolated database"
    settings = settings.model_copy(update={"database_url": engine.url.render_as_string(hide_password=False)})
    project, repo = "backup", "repository"
    with engine.begin() as conn:
        conn.execute(insert(t.project).values(id=project, name="backup"))
        conn.execute(insert(t.stream_counter).values(project_id=project))
        conn.execute(insert(t.repository_profile).values(project_id=project, ref=repo))
        conn.execute(
            insert(t.repository_binding).values(
                project_id=project,
                id=repo,
                url="https://github.com/example/repo",
                identity=repo,
                default_branch="main",
                profile_ref=repo,
                permissions={"can_read": True},
                permission_revision=1,
                epoch=0,
                revision=1,
                status="ready",
                remote_sha="a" * 40,
            )
        )
    put(engine, settings.data_dir, project, repo, "a" * 40)
    with engine.begin() as conn:
        conn.execute(update(t.code_graph).values(state="building", attempts=2, lease_owner="old", fence=4))
    bundle = create_backup(settings, tmp_path / "backup")
    assert not (bundle / "code-graphs").exists()
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    restored_dir = tmp_path / "restored"
    try:
        restore(bundle, settings.database_url, restored_dir)
        with engine.connect() as conn:
            row = conn.execute(select(t.code_graph)).one()
            assert (row.state, row.attempts, row.lease_owner, row.fence) == ("queued", 0, None, 5)
        assert GraphStore(restored_dir).read(graph_identity(project, repo), "a" * 40) is None
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("SET default_transaction_read_only = off"))
            conn.execute(text(f"ALTER DATABASE {engine.url.database} RESET default_transaction_read_only"))


def test_retention_uses_shared_live_reference(engine, tmp_path, monkeypatch):
    from aegisflow.admin import graph_retention
    from aegisflow.orchestration import code_graph

    calls = []

    def reference():
        calls.append(True)
        return code_graph.live_request_reference()

    monkeypatch.setattr(graph_retention, "live_request_reference", reference, raising=False)
    collect_graphs(engine, tmp_path)
    assert calls, "retention did not use live_request_reference"


def test_graph_refs_follow_rows_and_leave_other_git_refs(engine, make_project, bind_repository, tmp_path):
    from aegisflow.delivery.git import keep, run_git
    from tests.runtime.test_code_graph_docker import git_fixture

    clone = tmp_path / "clone"
    commit = git_fixture(clone)
    project = make_project("refs")
    repo = bind_repository(project, remote_sha=commit, clone_path=str(clone))
    ref = f"refs/aegisflow/code-graphs/{commit}"
    keep(clone, ref, commit)
    put(engine, tmp_path, project, repo, commit)
    collect_graphs(engine, tmp_path)
    assert run_git(clone, "show-ref", "--verify", ref)
    with engine.begin() as conn:
        conn.execute(delete(t.code_graph))
    collect_graphs(engine, tmp_path)
    assert run_git(clone, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""
    assert run_git(clone, "rev-parse", "refs/heads/main").decode().strip() == commit
    assert run_git(clone, "cat-file", "-t", commit) == b"commit\n"


def test_graph_refs_cleanup_tolerates_busy_clone(engine, make_project, bind_repository, tmp_path):
    from aegisflow.delivery.git import keep, run_git
    from tests.runtime.test_code_graph_docker import git_fixture

    clone = tmp_path / "clone"
    commit = git_fixture(clone)
    project = make_project("busy-refs")
    bind_repository(project, remote_sha=commit, clone_path=str(clone))
    ref = f"refs/aegisflow/code-graphs/{commit}"
    keep(clone, ref, commit)
    lock = clone / ".git" / (ref + ".lock")
    lock.write_text("busy")
    collect_graphs(engine, tmp_path)
    assert run_git(clone, "show-ref", "--verify", ref)
    lock.unlink()
    collect_graphs(engine, tmp_path)
    assert run_git(clone, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""


@pytest.mark.parametrize("operation", ["retention", "archive", "off", "failed", "dropped"])
def test_graph_refs_cleanup_lifecycle(engine, make_project, bind_repository, tmp_path, operation):
    from aegisflow.delivery.git import keep, run_git
    from tests.runtime.test_code_graph_docker import git_fixture

    clone = tmp_path / "clone"
    commit = git_fixture(clone)
    project = make_project("lifecycle-refs")
    repo = bind_repository(project, remote_sha="a" * 40, clone_path=str(clone))
    keep(clone, f"refs/aegisflow/code-graphs/{commit}", commit)
    put(engine, tmp_path, project, repo, commit, state="queued" if operation == "dropped" else "ready")
    with engine.begin() as conn:
        if operation == "archive":
            conn.execute(update(t.repository_binding).values(archived_at=NOW))
        elif operation == "off":
            conn.execute(update(t.repository_binding).values(code_map=False))
        elif operation == "failed":
            conn.execute(update(t.code_graph).values(state="failed", error_code="build_failed", attempts=2))
        elif operation == "dropped":
            conn.execute(update(t.code_graph).values(default_seen_at=NOW))
            queue(conn, project, repo, "a" * 40, "base_moved")
    collect_graphs(engine, tmp_path)
    assert run_git(clone, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""


def test_graph_refs_cleanup_finds_removed_clone_binding(engine, make_project, bind_repository, tmp_path):
    from aegisflow.delivery.git import keep, run_git
    from tests.runtime.test_code_graph_docker import git_fixture

    clone = tmp_path / "clones" / "removed"
    clone.parent.mkdir()
    commit = git_fixture(clone)
    project = make_project("removed-refs")
    repo = bind_repository(project, remote_sha=commit, clone_path="clones/removed")
    keep(clone, f"refs/aegisflow/code-graphs/{commit}", commit)
    with engine.begin() as conn:
        conn.execute(delete(t.repository_binding).where(t.repository_binding.c.id == repo))
    collect_graphs(engine, tmp_path, archived_only=True)
    assert run_git(clone, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""


def test_graph_refs_cleanup_tolerates_missing_clone(engine, make_project, bind_repository, tmp_path):
    project = make_project("missing-refs")
    bind_repository(project, clone_path="clones/missing", remote_sha="a" * 40)
    assert collect_graphs(engine, tmp_path) == 0
