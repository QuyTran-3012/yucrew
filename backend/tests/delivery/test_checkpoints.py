from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import Any

import pytest

from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.checkpoints import AcceptedDiff, task_head, task_start, workspace_seed
from aegisflow.delivery.git import run_git
from tests.api.conftest import *  # noqa: F403


def patch(name, text):
    return (
        f"diff --git a/{name} b/{name}\nnew file mode 100644\n"
        f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+{text}\n"
    ).encode()


def test_dependency_checkpoints_and_repair(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare", "--quiet")
    tree = run_git(repo, "mktree", input=b"").decode().strip()
    at = datetime(2026, 1, 1, tzinfo=UTC)
    # commit-tree requires a parent; create the initial commit with the same isolated runner.
    from aegisflow.delivery.git import _run

    env = {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
        "GIT_AUTHOR_DATE": "1767225600 +0000",
        "GIT_COMMITTER_DATE": "1767225600 +0000",
    }
    base = _run(repo, ("commit-tree", tree), b"base", None, 60, 1024, env).decode().strip()
    tasks = tuple(
        SimpleNamespace(key=k, depends_on=d, allowed_files=(f"{k}.txt",))
        for k, d in (("A", ()), ("B", ("A",)), ("C", ("B",)), ("D", ()))
    )
    plan = SimpleNamespace(tasks=tasks)
    blobs = {
        sha256(p).hexdigest(): p for p in (patch("A.txt", "a"), patch("B.txt", "b"), patch("D.txt", "d"))
    }
    diffs = {
        k: AcceptedDiff(
            artifact_id=k, blob_sha256=sha256(patch(f"{k}.txt", k.lower())).hexdigest(), task_key=k
        )
        for k in ("A", "B", "D")
    }
    kw: Any = dict(base_sha=base, plan=plan, diffs=diffs, load=blobs.__getitem__, keep_as="request", at=at)
    before = tuple(
        run_git(repo, *args) for args in [("symbolic-ref", "HEAD"), ("config", "--local", "--list")]
    )
    assert task_start(repo, task_key="D", **kw).start_sha == base
    b = task_start(repo, task_key="B", **kw)
    assert run_git(repo, "show", f"{b.start_sha}:A.txt") == b"a\n"
    assert b"D.txt" not in run_git(repo, "ls-tree", "-r", "--name-only", b.start_sha)
    c = task_start(repo, task_key="C", **kw)
    assert run_git(repo, "show", f"{c.start_sha}:B.txt") == b"b\n"
    head = task_head(repo, task_key="B", own=patch("B.txt", "b"), **kw)
    assert b"A.txt" not in run_git(repo, "diff", "--name-only", b.start_sha, head.head_sha)
    assert task_start(repo, task_key="B", **kw) == b
    assert run_git(repo, "rev-parse", "refs/aegisflow/request/B/start").decode().strip() == b.start_sha
    assert run_git(repo, "rev-parse", "refs/aegisflow/request/B/head").decode().strip() == head.head_sha
    assert workspace_seed(repo, start_sha=b.start_sha, own=patch("B.txt", "b")) == patch("B.txt", "b")
    assert workspace_seed(repo, start_sha=b.start_sha, own=None) is None
    with pytest.raises(DeliveryRejected, match="patch_conflict"):
        workspace_seed(repo, start_sha=b.start_sha, own=patch("A.txt", "changed"))
    replacement = patch("A.txt", "new")
    digest = sha256(replacement).hexdigest()
    blobs[digest] = replacement
    diffs["A"] = AcceptedDiff(artifact_id="new", blob_sha256=digest, task_key="A")
    assert task_start(repo, task_key="B", **kw).start_sha != b.start_sha
    assert (
        tuple(run_git(repo, *args) for args in [("symbolic-ref", "HEAD"), ("config", "--local", "--list")])
        == before
    )
    assert not (repo / "index").exists()
    diffs.pop("A")
    with pytest.raises(DeliveryRejected, match="checkpoint_missing"):
        task_start(repo, task_key="B", **kw)
    diffs["A"] = AcceptedDiff(artifact_id="bad", blob_sha256=digest, task_key="A")
    blobs[digest] = b"wrong"
    with pytest.raises(DeliveryRejected, match="digest_mismatch"):
        task_start(repo, task_key="B", **kw)
    tasks[0].depends_on = ("MISSING",)
    with pytest.raises(DeliveryRejected, match="dependency_invalid"):
        task_start(repo, task_key="B", **kw)
    tasks[0].depends_on = ("B",)
    with pytest.raises(DeliveryRejected, match="dependency_invalid"):
        task_start(repo, task_key="B", **kw)


def test_accepted_diffs_filters_and_selects_latest(engine, make_project, make_request):
    from uuid import uuid4

    from sqlalchemy import event, insert

    from aegisflow.db import tables as t
    from aegisflow.delivery.checkpoints import accepted_diffs
    from aegisflow.orchestration.registry import load_registry
    from tests.api.conftest import artifact_row

    project = make_project("checkpoint")
    request = make_request(project)
    task = uuid4().hex
    registry = load_registry(__import__("pathlib").Path(__file__).resolve().parents[3])
    stage = registry.workflows["feature"].per_task[0]
    with engine.begin() as conn:
        conn.execute(
            insert(t.task).values(
                project_id=project,
                request_id=request,
                id=task,
                key="A",
                title="A",
                status="queued",
                revision=1,
                token_estimate=1,
            )
        )
        ids = []
        for version, status, reason, revision in (
            (1, "succeeded", None, 1),
            (1, "succeeded", None, 2),
            (2, "succeeded", None, 3),
            (1, "failed", None, 4),
            (1, "succeeded", "superseded", 5),
        ):
            run, attempt = uuid4().hex, uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=run,
                    task_id=task,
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
            row = artifact_row(project, request, run, attempt, "diff")
            row.update(
                task_id=task,
                scope="task",
                revision=revision,
                created_at=datetime(2026, 1, revision, tzinfo=UTC),
            )
            conn.execute(insert(t.artifact).values(**row))
            ids.append(row["id"])
        statements = []

        def count(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(conn, "before_cursor_execute", count)
        try:
            result = accepted_diffs(conn, project, request, 1)
        finally:
            event.remove(conn, "before_cursor_execute", count)
        assert len(statements) == 1
        assert result["A"].artifact_id == ids[1]
        assert not accepted_diffs(conn, project, "missing", 1)
