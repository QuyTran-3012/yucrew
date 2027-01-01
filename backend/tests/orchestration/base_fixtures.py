"""Dữ liệu Git và phê duyệt cho kiểm thử đổi base."""

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import insert, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import request_steps
from aegisflow.context.manifests import ManifestMetadata
from aegisflow.context.pack import build_pack
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.base import digest_of
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import Checkpoint
from aegisflow.delivery.git import _run, run_git
from aegisflow.execution.fake_plan_content import _acceptance
from aegisflow.orchestration.base_change import impact_for
from tests.api.conftest import artifact_row
from tests.orchestration.conftest import REGISTRY, plan_design_bundle
from tests.orchestration.review_fixtures import _base, _task

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def commit(repo, parent, changes):
    index = repo.parent / "index"
    run_git(repo, "read-tree", parent, index=index)
    for path, content in changes.items():
        if content is None:
            run_git(
                repo, "update-index", "--index-info", input=f"0 {'0' * 40}\t{path}\n".encode(), index=index
            )
        else:
            blob = run_git(repo, "hash-object", "-w", "--stdin", input=content.encode()).strip()
            run_git(repo, "update-index", "--add", "--cacheinfo", "100644", blob.decode(), path, index=index)
    tree = run_git(repo, "write-tree", index=index).decode().strip()
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    return _run(repo, ("commit-tree", tree, "-p", parent), b"base", None, 60, 1024, env).decode().strip()


def build_base_case(
    engine,
    tmp_path,
    make_project,
    seed_gate,
    add_gate,
    owner,
    workflow="feature",
    *,
    include_pack=True,
    include_manifest=True,
):
    repo = tmp_path / "clone"
    repo.mkdir()
    initial = _base(repo)
    base = commit(
        repo,
        initial,
        {
            "src/app.py": "print(1)\n",
            "src/app.js": 'import "../README.md";\n',
            "README.md": "read\n",
            "outside.txt": "old\n",
        },
    )
    project = make_project("base-git")
    seeded = seed_gate(
        project, "pr", workflow=workflow, base_sha=base, head_sha=base, touches_ui=workflow == "refactor"
    )
    plan_gate = add_gate(project, seeded.request_id, "plan", workflow)
    store = BlobStore(tmp_path / "blobs")
    task = _task("TASK-1", ("src/**",))
    draft = Plan(
        version=1,
        digest="0" * 64,
        base_sha=base,
        workflow=workflow,
        acceptance_digest=digest_of(_acceptance()),
        config_digest=REGISTRY.digest,
        tasks=(task,),
        required_suites=("unit",),
        missing_skills=(),
    )
    plan = draft.model_copy(update={"digest": digest_of(draft, {"digest"})})
    pack = build_pack(SourceTree(repo, base), REGISTRY.digest)
    patch = (
        b"diff --git a/src/new.py b/src/new.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/src/new.py\n@@ -0,0 +1 @@\n+new\n"
    )
    checkpoint = Checkpoint(
        task_key="TASK-1",
        depends_on=(),
        allowed_files=("src/**",),
        patch=patch,
        patch_sha256=hashlib.sha256(patch).hexdigest(),
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == plan_gate.gate_run_id).values(status="succeeded")
        )
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == seeded.request_id)
            .values(payload=plan.model_dump(mode="json"), digest=plan.digest)
        )
        source = conn.execute(select(t.artifact).where(t.artifact.c.request_id == seeded.request_id)).first()
        assert source is not None
        if include_pack:
            conn.execute(
                insert(t.artifact).values(
                    **artifact_row(
                        project,
                        seeded.request_id,
                        source.stage_run_id,
                        source.attempt_id,
                        "context_pack",
                        base_sha=base,
                        content=pack.model_dump(mode="json"),
                    )
                )
            )
        for kind in ("candidate", "diff", "acceptance", "baseline"):
            conn.execute(
                insert(t.artifact).values(
                    **artifact_row(
                        project,
                        seeded.request_id,
                        source.stage_run_id,
                        source.attempt_id,
                        kind,
                        base_sha=base,
                    )
                )
            )
        stage = REGISTRY.workflows[workflow].planning[0]
        meta = ManifestMetadata(stage_id=stage, digest="c" * 64)
        if include_manifest:
            conn.execute(
                insert(t.context_manifest).values(
                    project_id=project,
                    request_id=seeded.request_id,
                    attempt_id=source.attempt_id,
                    stage_run_id=source.stage_run_id,
                    stage_id=stage,
                    status="compiled",
                    base_sha=base,
                    config_digest=REGISTRY.digest,
                    manifest_digest="c" * 64,
                    pack_sha256="d" * 64,
                    prompt_digest="e" * 64,
                    estimated_tokens=1,
                    window_tokens=100,
                    manifest=meta.model_dump(mode="json"),
                    parts=[],
                    dropped=[],
                )
            )
        conn.execute(
            update(t.gate)
            .where(t.gate.c.gate_run_id == plan_gate.gate_run_id)
            .values(design_bundle=plan_design_bundle(conn, project, seeded.request_id))
        )
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="plan-approval",
                request_id=seeded.request_id,
                gate_run_id=plan_gate.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=plan.digest,
                design_bundle=plan_design_bundle(conn, project, seeded.request_id),
                decision="approved",
                actor_id=owner,
                active=True,
            )
        )
        for kind in ("push", "pull_request"):
            conn.execute(
                insert(t.external_operation).values(
                    project_id=project,
                    id=kind,
                    request_id=seeded.request_id,
                    kind=kind,
                    status="confirmed",
                    base_sha=base,
                    head_sha=base,
                )
            )
        request = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        steps = request_steps(conn, REGISTRY, request)
        final = len(steps) - len(REGISTRY.workflows[workflow].final.stages)
        gate_index = next(
            i
            for i, step in enumerate(steps)
            if step.stage_id == REGISTRY.workflows[workflow].final.stages[-1]
        )
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == seeded.gate_run_id).values(step_index=gate_index)
        )
        conn.execute(update(t.request).where(t.request.c.id == seeded.request_id).values(cursor=final))

    def impact():
        with engine.connect() as conn:
            request = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
            return impact_for(conn, store, repo, request)

    return SimpleNamespace(
        engine=engine,
        repo=repo,
        base=base,
        initial=initial,
        seeded=seeded,
        store=store,
        checkpoint=checkpoint,
        impact=impact,
        workflow=workflow,
    )
