"""Bộ dựng dữ liệu Git và DB thật cho review ứng viên."""
# fmt: off
# ruff: noqa: E501, I001

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import hashlib
import json

from sqlalchemy import insert, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Plan, PlanTask, Security, Verify
from aegisflow.contracts.base import canonical_json, digest_of
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import Checkpoint, assemble
from aegisflow.delivery.git import _run, run_git
from aegisflow.execution.adapter import StageArtifact
from aegisflow.execution.fake_plan_content import _acceptance
from tests.api.conftest import artifact_row
from tests.orchestration.conftest import REGISTRY


def _base(repo: Path) -> str:
    run_git(repo, "init", "--bare", "--quiet")
    blobs = {
        name: run_git(repo, "hash-object", "-w", "--stdin", input=value.encode()).decode().strip()
        for name, value in {
            "CLAUDE.md": "base rule\n",
            "shared.txt": "base\n",
            "delete-me.txt": "remove me\n",
        }.items()
    }
    tree = "".join(f"100644 blob {sha}\t{name}\n" for name, sha in blobs.items())
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    tree_sha = run_git(repo, "mktree", input=tree.encode()).decode().strip()
    return _run(repo, ("commit-tree", tree_sha), b"base", None, 60, 1024, env).decode().strip()


def _patches() -> tuple[bytes, bytes]:
    return (
        b"""diff --git a/CLAUDE.md b/CLAUDE.md
--- a/CLAUDE.md
+++ b/CLAUDE.md
@@ -1 +1 @@
-base rule
+task one rule
diff --git a/shared.txt b/shared.txt
--- a/shared.txt
+++ b/shared.txt
@@ -1 +1 @@
-base
+task one
""",
        b"""diff --git a/delete-me.txt b/delete-me.txt
deleted file mode 100644
--- a/delete-me.txt
+++ /dev/null
@@ -1 +0,0 @@
-remove me
diff --git a/shared.txt b/shared.txt
--- a/shared.txt
+++ b/shared.txt
@@ -1 +1 @@
-task one
+candidate
""",
    )


def _artifact(
    project, request, run, attempt, kind, data, store, *, task_id=None, scope="request", head_sha=None
):
    digest = store.write(data)
    return artifact_row(
        project,
        request,
        run,
        attempt,
        kind,
        task_id=task_id,
        scope=scope,
        head_sha=head_sha,
        sha256=digest,
        blob_sha256=digest,
        size_bytes=len(data),
        content=None if kind in ("diff", "handoff") else json.loads(data),
    )


def _run_with_artifact(
    conn,
    project,
    request,
    stage,
    task_id,
    kind,
    data,
    store,
    *,
    status="succeeded",
    reason=None,
    head_sha=None,
):
    run, attempt = uuid4().hex, uuid4().hex
    conn.execute(insert(t.stage_run).values(project_id=project, request_id=request, id=run, task_id=task_id,
        stage_id=stage, scope="task" if task_id else "request", revision=1, status=status, reason=reason, plan_version=1))
    conn.execute(insert(t.attempt).values(project_id=project, request_id=request, stage_run_id=run, id=attempt,
        generation=1, policy_epoch=0, ended_at=None))
    conn.execute(insert(t.artifact).values(**_artifact(project, request, run, attempt, kind, data, store,
        task_id=task_id, scope="task" if task_id else "request", head_sha=head_sha)))
    return run, attempt


def _task(key, files, depends=()):
    return PlanTask(
        key=key,
        title=key,
        goal=key,
        allowed_files=files,
        depends_on=depends,
        tests=("test_works",),
        criteria=("AC-1",),
        touches_ui=False,
        touches_backend=False,
        risk="low",
        skills=(),
    )


def build_review_case(engine, make_project, make_request, tmp_path):
    project = make_project("review")
    repo = tmp_path / "clone"
    repo.mkdir()
    base = _base(repo)
    request = make_request(project, status="running", base_sha=base, head_sha=base)
    store = BlobStore(tmp_path / "blobs")
    acceptance = _acceptance()
    tasks = (
        _task("TASK-001", ("CLAUDE.md", "shared.txt")),
        _task("TASK-002", ("shared.txt", "delete-me.txt"), ("TASK-001",)),
    )
    draft = Plan(
        version=1,
        digest="0" * 64,
        base_sha=base,
        workflow="feature",
        acceptance_digest=digest_of(acceptance),
        config_digest=REGISTRY.digest,
        tasks=tasks,
        required_suites=("unit",),
        missing_skills=(),
    )
    plan = draft.model_copy(update={"digest": digest_of(draft, {"digest"})})
    patches = _patches()
    checkpoints = tuple(
        Checkpoint(
            task_key=t.key,
            depends_on=t.depends_on,
            allowed_files=t.allowed_files,
            patch=p,
            patch_sha256=hashlib.sha256(p).hexdigest(),
        )
        for t, p in zip(tasks, patches, strict=True)
    )
    with engine.connect() as conn:
        created_at = conn.execute(t.request.select().where(t.request.c.id == request)).one().created_at
    candidate = assemble(
        repo, base, checkpoints, ("TASK-001", "TASK-002"), message="REQ-001: Request", at=created_at
    )
    head, task_ids = candidate.head_sha, {task.key: uuid4().hex for task in tasks}
    stage = REGISTRY.workflows["feature"].per_task[0]
    verify = Verify.model_validate({
        "scope": "request", "snapshot_id": "snapshot", "head_sha": head,
        "commands": [{"cmd": "unit", "exit_code": 0, "duration_s": 0.1, "output_tail": ""}],
        "suites": [{"id": "unit", "executed": 1, "passed": 1, "failed": 0, "skipped": 0, "test_ids": ["test_works"]}],
        "passed": True,
    })
    security = Security(findings=(), llm_notes="", passed=True)
    handoffs = {
        "TASK-001": b'{"task_key":"TASK-001","changed_files":["CLAUDE.md","shared.txt"],"decisions":[],"open_questions":[],"tests_added":[]}',
        "TASK-002": b'{"task_key":"TASK-002","changed_files":["shared.txt","delete-me.txt"],"decisions":[],"open_questions":[],"tests_added":[]}',
    }
    plan_data, acceptance_data = (
        canonical_json(plan.model_dump(mode="json")),
        canonical_json(acceptance.model_dump(mode="json")),
    )
    with engine.begin() as conn:
        plan_run, plan_attempt = _run_with_artifact(
            conn, project, request, REGISTRY.workflows["feature"].planning[0], None, "plan", plan_data, store
        )
        acceptance_row = _artifact(
            project, request, plan_run, plan_attempt, "acceptance", acceptance_data, store
        )
        conn.execute(insert(t.artifact).values(**acceptance_row))
        plan_row = conn.execute(t.artifact.select().where(t.artifact.c.project_id == project,
            t.artifact.c.request_id == request, t.artifact.c.kind == "plan")).first()
        conn.execute(
            insert(t.plan).values(
                project_id=project,
                request_id=request,
                version=1,
                digest=plan.digest,
                artifact_id=plan_row.id,
                payload=plan.model_dump(mode="json"),
            )
        )
        for task in tasks:
            conn.execute(
                insert(t.task).values(
                    project_id=project,
                    request_id=request,
                    id=task_ids[task.key],
                    key=task.key,
                    title=task.title,
                    status="completed",
                    revision=1,
                    token_estimate=1,
                )
            )
        for task, patch, handoff in zip(tasks, patches, handoffs.values(), strict=True):
            _run_with_artifact(conn, project, request, stage, task_ids[task.key], "diff", patch, store)
            _run_with_artifact(conn, project, request, stage, task_ids[task.key], "handoff", handoff, store)
        for key, status, reason in (("TASK-001", "succeeded", "superseded"), ("TASK-002", "failed", None)):
            _run_with_artifact(
                conn,
                project,
                request,
                stage,
                task_ids[key],
                "handoff",
                handoffs[key],
                store,
                status=status,
                reason=reason,
            )
        run, attempt = uuid4().hex, uuid4().hex
        conn.execute(insert(t.stage_run).values(project_id=project, request_id=request, id=run, stage_id="review",
            scope="request", revision=1, status="running", plan_version=1))
        conn.execute(insert(t.attempt).values(project_id=project, request_id=request, stage_run_id=run, id=attempt,
            generation=1, policy_epoch=0, holds_write=True, lease_expires_at=datetime(2099, 1, 1, tzinfo=UTC)))
        for kind, value in (("verify", verify), ("security", security)):
            data = canonical_json(value.model_dump(mode="json"))
            conn.execute(
                insert(t.artifact).values(
                    **_artifact(project, request, run, attempt, kind, data, store, head_sha=head)
                )
            )
        conn.execute(update(t.request).where(t.request.c.id == request).values(head_sha=head))
    verify_data, security_data = (canonical_json(v.model_dump(mode="json")) for v in (verify, security))
    artifacts = {name: StageArtifact(id=name, sha256=store.write(value), content=value)
        for name, value in (("plan", plan_data), ("acceptance", acceptance_data), ("verify", verify_data), ("security", security_data))}
    data = SimpleNamespace(
        project_id=project,
        request_id=request,
        request_key="REQ-001",
        title="Request",
        description=None,
        workflow="feature",
        design_choice=None,
        design_scope=None,
        intake_facts=None,
        touches_ui=False,
        touches_backend=False,
        stage_id="review",
        task_key=None,
        run_id=run,
        attempt_id=attempt,
        generation=1,
        policy_epoch=0,
        route=None,
        plan_version=1,
        base_sha=base,
        head_sha=head,
        snapshot_id="snapshot",
        artifacts=artifacts,
        feedback={},
        owner_feedback=None,
        manager_note=None,
        fresh_environment=False,
        last_error=None,
        previous_plan=None,
        carried_bases=(),
        cli=None,
    )
    return SimpleNamespace(
        engine=engine,
        store=store,
        repo=repo,
        data=data,
        base=base,
        head=head,
        candidate=candidate,
        handoffs=handoffs,
        plan=plan,
        acceptance=acceptance,
        task_ids=task_ids,
        verify=verify,
        security=security,
    )
