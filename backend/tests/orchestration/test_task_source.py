from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, insert, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import _run, run_git
from aegisflow.execution.task_source import load_task_source, tree_sha
from tests.api.conftest import artifact_row
from tests.delivery.test_checkpoints import patch
from tests.orchestration.conftest import REGISTRY


@pytest.fixture
def source_fixture(engine, make_project, make_request, tmp_path):
    project = make_project("source")
    request = make_request(project)
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare", "--quiet")
    tree = run_git(repo, "mktree", input=b"").decode().strip()
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    base = _run(repo, ("commit-tree", tree), b"base", None, 60, 1024, env).decode().strip()
    store = BlobStore(tmp_path / "blobs")
    stage = REGISTRY.workflows["feature"].per_task[0]
    ids = {}
    with engine.begin() as conn:
        run, attempt = uuid4().hex, uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=run,
                stage_id=stage,
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                id=attempt,
                stage_run_id=run,
                generation=1,
                policy_epoch=0,
            )
        )
        row = artifact_row(project, request, run, attempt, "plan")
        conn.execute(insert(t.artifact).values(**row))
        tasks = []
        for i in range(1, 13):
            key = f"TASK-{i}"
            ids[key] = uuid4().hex
            conn.execute(
                insert(t.task).values(
                    project_id=project,
                    request_id=request,
                    id=ids[key],
                    key=key,
                    title=key,
                    status="queued",
                    revision=1,
                    token_estimate=1,
                )
            )
            tasks.append(
                dict(
                    key=key,
                    title=key,
                    goal="goal",
                    allowed_files=[f"{key}.txt"],
                    depends_on=["TASK-1"] if i == 2 else [],
                    tests=[],
                    criteria=[],
                    touches_ui=False,
                    touches_backend=False,
                    risk="low",
                    skills=[],
                )
            )
        payload = dict(
            version=1,
            digest="a" * 64,
            base_sha=base,
            workflow="feature",
            acceptance_digest="a" * 64,
            config_digest="a" * 64,
            tasks=tasks,
            required_suites=[],
            missing_skills=[],
        )
        conn.execute(
            insert(t.plan).values(
                project_id=project,
                request_id=request,
                version=1,
                digest="a" * 64,
                artifact_id=row["id"],
                payload=payload,
            )
        )
    data = SimpleNamespace(
        project_id=project,
        request_id=request,
        task_key="TASK-2",
        manager_note=None,
        fresh_environment=False,
        run_id="current",
        plan_version=1,
        base_sha=base,
    )

    def add(key, kind, content, *, status="succeeded", reason=None, version=1, run_id=None):
        run, attempt = run_id or uuid4().hex, uuid4().hex
        digest = store.write(content)
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=run,
                    task_id=ids[key],
                    stage_id=stage,
                    scope="task",
                    revision=1,
                    status=status,
                    reason=reason,
                    plan_version=version,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    id=attempt,
                    stage_run_id=run,
                    generation=1,
                    policy_epoch=0,
                )
            )
            row = artifact_row(
                project,
                request,
                run,
                attempt,
                kind,
                task_id=ids[key],
                scope="task",
                sha256=digest,
                blob_sha256=digest,
                size_bytes=len(content),
            )
            conn.execute(insert(t.artifact).values(**row))
        return digest

    return SimpleNamespace(
        data=data, add=add, repo=repo, store=store, base=base, engine=engine, payload=payload
    )


def test_repair_and_dependency(source_fixture):
    f = source_fixture
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    own = patch("TASK-2.txt", "b")
    f.add("TASK-2", "diff", own, reason="superseded")
    f.add("TASK-2", "diff", patch("TASK-2.txt", "failed"), status="failed")
    f.add("TASK-2", "diff", patch("TASK-2.txt", "old plan"), version=2)
    result = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert result is not None
    assert result.seed == own and not result.seed_dropped
    assert result.handoffs["TASK-1"] == b"handoff"
    assert run_git(f.repo, "show", f"{result.start_sha}:TASK-1.txt") == b"a\n"
    assert run_git(f.repo, "show", f"{result.work_sha}:TASK-2.txt") == b"b\n"
    assert run_git(f.repo, "diff", "--name-only", result.start_sha, result.work_sha) == b"TASK-2.txt\n"
    assert load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data) == result
    f.add("TASK-1", "diff", patch("TASK-1.txt", "new"))
    changed = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert changed is not None
    assert changed.start_sha != result.start_sha
    assert changed.seed == own and not changed.seed_dropped
    assert run_git(f.repo, "show", f"{changed.start_sha}:TASK-1.txt") == b"new\n"
    assert run_git(f.repo, "show", f"{changed.work_sha}:TASK-2.txt") == b"b\n"
    f.data.task_key = "TASK-3"
    independent = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert independent is not None
    assert independent.start_sha == f.base


def test_missing_handoff_corruption_and_conflict(source_fixture):
    f = source_fixture
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    with pytest.raises(DeliveryRejected, match="checkpoint_missing"):
        load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    digest = f.add("TASK-1", "handoff", b"handoff")
    f.add("TASK-2", "patch", patch("TASK-1.txt", "conflict"))
    result = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert result is not None
    assert result.seed is None and result.seed_dropped and result.start_sha == result.work_sha
    f.store._path(digest).chmod(0o600)
    f.store._path(digest).write_bytes(b"bad")
    with pytest.raises(ArtifactError, match="artifact_corrupt"):
        load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)


def test_no_task_and_missing_plan(source_fixture):
    f = source_fixture
    f.data.task_key = None
    assert load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data) is None
    f.data.task_key = "TASK-2"
    f.data.plan_version = 99
    with pytest.raises(DeliveryRejected, match="dependency_invalid"):
        load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)


def test_fixed_query_count_and_connection_returned(source_fixture, monkeypatch):
    from aegisflow.execution import task_source

    f = source_fixture
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    counts = []
    statements = []

    def count(*args):
        statements.append(1)

    event.listen(f.engine, "before_cursor_execute", count)
    original = task_source.task_start
    baseline = f.engine.pool.checkedout()

    def checked(*args, **kwargs):
        assert f.engine.pool.checkedout() == baseline
        return original(*args, **kwargs)

    monkeypatch.setattr(task_source, "task_start", checked)
    try:
        for size in (2, 12):
            payload = {**f.payload, "tasks": f.payload["tasks"][:size]}
            with f.engine.begin() as conn:
                conn.execute(
                    update(t.plan)
                    .where(
                        t.plan.c.project_id == f.data.project_id,
                        t.plan.c.request_id == f.data.request_id,
                        t.plan.c.version == 1,
                    )
                    .values(payload=payload)
                )
            statements.clear()
            f.data.task_key = "TASK-2"
            load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
            counts.append(len(statements))
    finally:
        event.remove(f.engine, "before_cursor_execute", count)
    assert counts[0] == counts[1] <= 6


def test_patch_seed_and_current_run_excluded(source_fixture):
    f = source_fixture
    f.data.task_key = "TASK-3"
    own = patch("TASK-3.txt", "patch")
    f.add("TASK-3", "patch", own)
    f.add("TASK-3", "diff", patch("TASK-3.txt", "current"), run_id="current")
    result = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert result is not None
    assert result.seed == own
    assert run_git(f.repo, "show", f"{result.work_sha}:TASK-3.txt") == b"patch\n"


def test_tree_sha_compares_content_across_distinct_commits(source_fixture):
    repo = source_fixture.repo
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (
            ("NAME", "Test"),
            ("EMAIL", "test@localhost"),
            ("DATE", "1767225601 +0000"),
        )
    }
    same_tree_commit = (
        _run(
            repo,
            ("commit-tree", tree_sha(repo, source_fixture.base), "-p", source_fixture.base),
            b"different commit",
            None,
            60,
            1024,
            env,
        )
        .decode()
        .strip()
    )
    assert same_tree_commit != source_fixture.base
    assert tree_sha(repo, same_tree_commit) == tree_sha(repo, source_fixture.base)


def test_repair_round_ignores_temporary_grants_and_replaces_older_report(source_fixture):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from aegisflow.orchestration.repair import repair_round

    f = source_fixture
    at = datetime.now(UTC)
    project, request = f.data.project_id, f.data.request_id
    stage = next(
        key for key, value in REGISTRY.stages.items() if "review" in {output.name for output in value.outputs}
    )
    current = SimpleNamespace(queued_at=at + timedelta(seconds=4), plan_version=1)
    with f.engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(base_sha=f.base))
        request_row = conn.execute(select(t.request).where(t.request.c.id == request)).one()
        report_ids = []
        for index, key in enumerate(("TASK-1", "TASK-3")):
            failed, attempt = uuid4().hex, uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=failed,
                    stage_id=stage,
                    scope="request",
                    status="failed",
                    revision=1,
                    plan_version=1,
                    queued_at=at + timedelta(seconds=index * 5),
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    id=attempt,
                    stage_run_id=failed,
                    generation=1,
                    policy_epoch=0,
                )
            )
            row = artifact_row(
                project,
                request,
                failed,
                attempt,
                "review",
                base_sha=f.base,
                content={
                    "verdict": "changes",
                    "must_fix": [{"task_key": key, "file": f"{key}.txt", "problem": "Issue", "fix": "Fix"}],
                    "follow_up": [],
                },
            )
            report_ids.append(row["id"])
            conn.execute(insert(t.artifact).values(**row))
            conn.execute(
                insert(t.retry_grant).values(
                    project_id=project,
                    request_id=request,
                    id=uuid4().hex,
                    logical_job=failed,
                    cause="review",
                    ordinal=1,
                    at=at + timedelta(seconds=index * 5 + 1),
                )
            )
        conn.execute(
            insert(t.retry_grant).values(
                project_id=project,
                request_id=request,
                id=uuid4().hex,
                logical_job="temporary-job",
                cause="temporary",
                ordinal=1,
                at=at + timedelta(seconds=3),
            )
        )
        first = repair_round(conn, request_row, current)
        assert first is not None and first[1].id == report_ids[0] and first[3] == {"TASK-1"}
        current.queued_at = at + timedelta(seconds=7)
        later = repair_round(conn, request_row, current)
        assert later is not None and later[1].id == report_ids[1] and later[3] == {"TASK-3"}


def test_task_graph_queues_source_and_survives_database_failure(source_fixture, bind_repository, caplog):
    from typing import Any, cast

    from sqlalchemy import select

    from aegisflow.execution.task_source import queue_task_graph

    f = source_fixture
    repo = bind_repository(f.data.project_id, remote_sha=f.base)
    queue_task_graph(f.engine, f.data, f.base, f.repo)
    with f.engine.connect() as conn:
        row = conn.execute(select(t.code_graph)).one()
        assert (row.repository_id, row.commit_sha, row.reason) == (repo, f.base, "task")

    class Broken:
        def begin(self):
            raise RuntimeError("private")

    queue_task_graph(cast(Any, Broken()), f.data, f.base, f.repo)
    assert "graph_queue_failed" in caplog.text
    assert "private" not in caplog.text


def test_dependent_start_and_verified_work_have_same_tree_but_distinct_commits(source_fixture):
    f = source_fixture
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    f.data.task_key = "TASK-1"
    first = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    f.data.task_key = "TASK-2"
    second = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert first is not None and second is not None
    assert first.work_sha != second.start_sha
    assert tree_sha(f.repo, first.work_sha) == tree_sha(f.repo, second.start_sha)


def test_verified_task_queues_dependent_start_early(source_fixture, bind_repository):
    from sqlalchemy import select

    from aegisflow.execution.task_source import _snapshot, queue_dependent_graphs

    f = source_fixture
    bind_repository(f.data.project_id, remote_sha=f.base)
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    f.data.task_key = "TASK-1"
    snapshot = _snapshot(f.engine, f.data)
    queue_dependent_graphs(f.engine, f.store, f.repo, f.data, snapshot)
    f.data.task_key = "TASK-2"
    second = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert second is not None
    with f.engine.connect() as conn:
        assert conn.scalar(select(t.code_graph.c.commit_sha)) == second.start_sha


def test_worker_graph_builds_task_commits_after_base_moves(
    source_fixture, bind_repository, tmp_path, monkeypatch
):
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    from sqlalchemy import select

    from aegisflow.delivery.git import commit_tree
    from aegisflow.execution.task_source import _snapshot, queue_dependent_graphs, queue_task_graph
    from aegisflow.orchestration import graph_cycle, worker
    from aegisflow.runtime import code_graph
    from aegisflow.settings import Settings

    f = source_fixture
    repo = bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo))
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    f.add("TASK-2", "diff", patch("TASK-2.txt", "b"))
    image = "sha256:" + "a" * 64
    monkeypatch.setattr(graph_cycle, "image_digest", lambda value: image)
    monkeypatch.setattr(code_graph, "_check_image", lambda value: None)
    monkeypatch.setattr(
        code_graph, "_run_box", lambda *args, **kwargs: (0, b'{"nodes":[],"links":[]}', False)
    )
    service = worker.WorkerService(
        f.engine,
        f.store,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        data_dir=tmp_path,
        settings=Settings(database_url="unused", data_dir=tmp_path, graph_image=image),
    )
    assert service.graph_cycle is not None

    def queue_sources():
        f.data.task_key = "TASK-1"
        first = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
        assert first is not None
        queue_task_graph(f.engine, f.data, first.work_sha, f.repo)
        queue_dependent_graphs(f.engine, f.store, f.repo, f.data, _snapshot(f.engine, f.data))
        f.data.task_key = "TASK-2"
        second = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
        assert second is not None
        queue_task_graph(f.engine, f.data, second.work_sha, f.repo)
        return {first.work_sha, second.start_sha, second.work_sha}

    old = queue_sources()
    f.data.base_sha = commit_tree(
        f.repo, tree_sha(f.repo, f.base), f.base, message="base moved", at=datetime(2026, 1, 2, tzinfo=UTC)
    )
    new = queue_sources()
    assert old.isdisjoint(new)
    with f.engine.connect() as conn:
        assert set(conn.scalars(select(t.code_graph.c.commit_sha))) == old | new
    for sha in old | new:
        assert run_git(f.repo, "cat-file", "-e", f"{sha}^{{commit}}") == b""
        assert run_git(f.repo, "rev-parse", f"refs/aegisflow/code-graphs/{sha}").decode().strip() == sha
    for _ in old | new:
        assert service.graph_cycle.run(lambda: False)
    with f.engine.connect() as conn:
        assert set(conn.scalars(select(t.code_graph.c.state))) == {"ready"}
        assert set(conn.scalars(select(t.code_graph.c.repository_id))) == {repo}


def test_final_verify_queues_all_rebased_task_graphs(source_fixture, bind_repository):
    from sqlalchemy import select

    from aegisflow.execution.task_source import _snapshot, queue_snapshot_task_graphs

    f = source_fixture
    bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo))
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    f.add("TASK-2", "diff", patch("TASK-2.txt", "b"))
    snapshot = _snapshot(f.engine, f.data)
    f.data.task_key = None
    queue_snapshot_task_graphs(f.engine, f.store, f.repo, f.data, snapshot)
    with f.engine.connect() as conn:
        queued = set(conn.scalars(select(t.code_graph.c.commit_sha)))
    f.data.task_key = "TASK-1"
    first = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    f.data.task_key = "TASK-2"
    second = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert first and second
    assert {first.work_sha, second.start_sha, second.work_sha} <= queued


def test_disabled_graph_does_not_create_task_graph_objects(source_fixture, bind_repository, monkeypatch):
    from aegisflow.execution import task_source

    f = source_fixture
    bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo), code_map=False)
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    snapshot = task_source._snapshot(f.engine, f.data)
    monkeypatch.setattr(
        task_source, "task_start", lambda *args, **kwargs: pytest.fail("disabled graph created git objects")
    )
    task_source.queue_snapshot_task_graphs(f.engine, f.store, f.repo, f.data, snapshot)


def test_task_graph_does_not_leave_ref_when_switch_wins(source_fixture, bind_repository, monkeypatch):
    from sqlalchemy import update

    from aegisflow.delivery.git import keep
    from aegisflow.execution import task_source

    f = source_fixture
    bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo))

    def switched(clone, ref, commit):
        keep(clone, ref, commit)
        with f.engine.begin() as conn:
            conn.execute(update(t.repository_binding).values(code_map=False))

    monkeypatch.setattr(task_source, "keep", switched)
    task_source.queue_task_graph(f.engine, f.data, f.base, f.repo)
    assert run_git(f.repo, "for-each-ref", "--format=%(refname)", "refs/aegisflow/code-graphs/") == b""


@pytest.mark.parametrize("case", ["chain", "different", "corrupt", "row-digest", "other-repository"])
def test_task_graph_reuses_only_checked_tree_in_same_repository(
    source_fixture, bind_repository, make_project, tmp_path, monkeypatch, case
):
    from sqlalchemy import insert, select, update

    from aegisflow.execution.task_source import queue_task_graph
    from aegisflow.orchestration import graph_cycle
    from aegisflow.orchestration.code_graph import graph_identity
    from aegisflow.runtime.code_graph import GraphStore, OmittedFiles

    f = source_fixture
    repository = bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo))
    f.add("TASK-1", "diff", patch("TASK-1.txt", "a"))
    f.add("TASK-1", "handoff", b"handoff")
    f.add("TASK-2", "diff", patch("TASK-2.txt", "b"))
    f.data.task_key = "TASK-1"
    first = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    f.data.task_key = "TASK-2"
    second = load_task_source(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert first is not None and second is not None
    assert first.work_sha != second.start_sha
    image = "sha256:" + "a" * 64
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _: image)
    calls = []

    def builder(clone, data, identity, commit, **kwargs):
        calls.append(commit)
        return GraphStore(data).publish(
            identity,
            commit,
            b'{"nodes":[],"links":[]}',
            image=image,
            files=1,
            duration=1,
            omitted=OmittedFiles(),
        )

    cycle = graph_cycle.GraphCycle(f.engine, tmp_path, "tree-reuse", builder=builder)
    if case == "other-repository":
        other = make_project("other-tree")
        other_repository = bind_repository(other, clone_path=str(f.repo), remote_sha=f.base)
        metadata = builder(f.repo, tmp_path, graph_identity(other, other_repository), first.work_sha)
        with f.engine.begin() as conn:
            conn.execute(
                insert(t.code_graph).values(
                    project_id=other,
                    repository_id=other_repository,
                    commit_sha=first.work_sha,
                    tree_sha=tree_sha(f.repo, first.work_sha),
                    state="ready",
                    reason="task",
                    sha256=metadata.sha256,
                    size_bytes=metadata.size_bytes,
                )
            )
    else:
        queue_task_graph(f.engine, f.data, first.work_sha, f.repo)
        assert cycle.run(lambda: False)
        if case == "corrupt":
            GraphStore(tmp_path).path(
                graph_identity(f.data.project_id, repository), first.work_sha
            ).write_bytes(b"bad")
        if case == "row-digest":
            with f.engine.begin() as conn:
                conn.execute(update(t.code_graph).values(sha256="0" * 64))
    target = second.work_sha if case == "different" else second.start_sha
    queue_task_graph(f.engine, f.data, target, f.repo)
    assert cycle.run(lambda: False)
    assert len(calls) == (1 if case == "chain" else 2)
    stored = GraphStore(tmp_path).read(graph_identity(f.data.project_id, repository), target)
    assert stored is not None and stored[0].commit == target
    with f.engine.connect() as conn:
        row = conn.execute(
            select(t.code_graph).where(
                t.code_graph.c.repository_id == repository, t.code_graph.c.commit_sha == target
            )
        ).one()
        assert row.tree_sha == tree_sha(f.repo, target)
        assert row.state == "ready"
        if case == "corrupt":
            assert (
                conn.scalar(
                    select(t.code_graph.c.error_code).where(t.code_graph.c.commit_sha == first.work_sha)
                )
                == "graph_corrupt"
            )


@pytest.mark.parametrize("tree_known", [True, False])
def test_task_graph_waits_for_building_twin_without_attempt(
    source_fixture, bind_repository, tmp_path, monkeypatch, tree_known
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.delivery.git import commit_tree
    from aegisflow.execution.task_source import queue_task_graph
    from aegisflow.orchestration import graph_cycle

    f = source_fixture
    bind_repository(f.data.project_id, remote_sha=f.base, clone_path=str(f.repo))
    twin = commit_tree(f.repo, tree_sha(f.repo, f.base), f.base, message="twin", at=datetime.now(UTC))
    queue_task_graph(f.engine, f.data, f.base, f.repo)
    queue_task_graph(f.engine, f.data, twin, f.repo)
    with f.engine.begin() as conn:
        conn.execute(
            update(t.code_graph)
            .where(t.code_graph.c.commit_sha == f.base)
            .values(
                state="building",
                lease_owner="another-worker",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        if not tree_known:
            conn.execute(update(t.code_graph).where(t.code_graph.c.commit_sha == twin).values(tree_sha=None))
    monkeypatch.setattr(graph_cycle, "image_digest", lambda _: "sha256:" + "a" * 64)
    cycle = graph_cycle.GraphCycle(
        f.engine, tmp_path, "tree-wait", builder=lambda *a, **k: pytest.fail("building twin must wait")
    )
    assert cycle.run(lambda: False)
    with f.engine.connect() as conn:
        row = conn.execute(select(t.code_graph).where(t.code_graph.c.commit_sha == twin)).one()
        assert row.state == "queued" and row.attempts == 0
        assert row.lease_owner is None
