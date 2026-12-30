import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select, update


def _git_repo(root: Path, files: dict[str, str] | None = None) -> tuple[Path, str]:
    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    (root / "src").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# rules\n```aegisflow\nallowed: yes\n```\n", encoding="utf-8")
    (root / "src/planner.ts").write_text("export const plan = 1;\n", encoding="utf-8")
    (root / "src/planner.test.ts").write_text("test('plan', () => {});\n", encoding="utf-8")
    for name, text in (files or {}).items():
        (root / name).write_text(text, encoding="utf-8")
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "test")):
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *args),
            cwd=root,
            env=env,
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    sha = subprocess.run(
        ("git", "rev-parse", "HEAD"),
        cwd=root,
        env=env,
        check=True,
        timeout=10,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return root, sha


def prepared(stage_id, run_seed, db, tmp_path, files=None):
    from aegisflow.context.compiler import InputArtifact
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.execution.adapter import StageArtifact, StageInput
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.context.test_compiler import full_input, raw
    from tests.context.test_resolver import _config_and_registry

    registry, config = _config_and_registry()
    _registry, _manifest, _sources, inputs = full_input(stage_id)
    from aegisflow.db import tables as t

    project, request, run = run_seed()
    lease = claim(db, project, run, "test", policy=EnginePolicy(lease_ttl_s=300))
    assert isinstance(lease, Lease)
    db.commit()
    db.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(stage_id=stage_id))
    db.commit()
    root, base_sha = _git_repo(tmp_path / stage_id, files)
    artifacts = dict(inputs.artifacts)
    if "plan" in artifacts:
        plan = Plan.model_validate(json.loads(artifacts["plan"].content))
        task = plan.tasks[-1].model_copy(update={"allowed_files": ("src/**/*.ts", "src/**/*.md")})
        plan = plan.model_copy(update={"base_sha": base_sha, "tasks": (*plan.tasks[:-1], task)})
        content = raw(plan.model_dump(mode="json"))
        artifacts["plan"] = InputArtifact(sha256=hashlib.sha256(content).hexdigest(), content=content)
    for name, value in tuple(artifacts.items()):
        try:
            parsed = json.loads(value.content)
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(parsed, dict) and parsed.get("base_sha") == "a" * 40:
            parsed["base_sha"] = base_sha
            content = raw(parsed)
            artifacts[name] = InputArtifact(sha256=hashlib.sha256(content).hexdigest(), content=content)
    stage_artifacts = {
        name: StageArtifact(id=name, sha256=value.sha256, content=value.content)
        for name, value in artifacts.items()
    }
    data = StageInput(
        project_id=project,
        request_id=request,
        request_key="REQ-1",
        title="Request title",
        description="Request description",
        workflow="feature",
        touches_ui=False,
        touches_backend=False,
        stage_id=stage_id,
        task_key="TASK-2",
        run_id=run,
        attempt_id=lease.attempt_id,
        generation=lease.generation,
        policy_epoch=lease.policy_epoch,
        plan_version=1,
        base_sha=base_sha,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts=stage_artifacts,
    )
    return {
        "config": config,
        "data": data,
        "db": db,
        "lease": lease,
        "project": project,
        "request": request,
        "registry": registry,
        "root": root,
        "run": run,
    }


def test_stage_blocked_preserves_metadata():
    from aegisflow.execution.stage_context import StageBlocked

    error = StageBlocked("rule_conflict", ("AGENTS.md:1",))
    assert error.reason == "rule_conflict"
    assert error.items == ("AGENTS.md:1",)


def test_find_clone_missing_request(db, tmp_path):
    from aegisflow.execution.stage_context import find_clone

    assert find_clone(db, "missing", "missing", tmp_path) is None


def test_missing_revision_records_blocked(engine, db, run_seed, tmp_path):
    import os
    import subprocess

    from sqlalchemy import select

    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    for args in (
        ("init",),
        (
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "test",
        ),
    ):
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *args),
            cwd=tmp_path,
            env=env,
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    from aegisflow.context.manifests import load_manifest
    from aegisflow.db import tables as t
    from aegisflow.execution.adapter import StageInput
    from aegisflow.execution.stage_context import StageBlocked, prepare_stage
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.context.test_resolver import _config_and_registry

    project, request, run = run_seed()
    lease = claim(db, project, run, "test", policy=EnginePolicy(lease_ttl_s=300))
    assert isinstance(lease, Lease)
    stage = db.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
    db.commit()
    registry, config = _config_and_registry()
    data = StageInput(
        project_id=project,
        request_id=request,
        request_key="REQ-1",
        title="test",
        description=None,
        workflow="feature",
        touches_ui=False,
        touches_backend=False,
        stage_id=stage,
        task_key=None,
        run_id=run,
        attempt_id=lease.attempt_id,
        generation=lease.generation,
        policy_epoch=lease.policy_epoch,
        plan_version=1,
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts={},
    )
    with pytest.raises(StageBlocked) as error:
        prepare_stage(
            engine,
            clone=tmp_path,
            config=config,
            registry=registry,
            stage_input=data,
            certified=frozenset({("claude", "read"), ("claude", "edit")}),
            window_tokens=100000,
        )
    assert error.value.reason == "revision_missing"
    row = load_manifest(db, project, lease.attempt_id)
    assert row is not None and row.status == "blocked" and row.reason == "revision_missing"


def _prepare(item, engine):
    from aegisflow.execution.stage_context import prepare_stage

    return prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
    )


def test_prepare_stage_compiles_one_manifest_for_each_llm_stage(engine, db, run_seed, tmp_path):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.orchestration.outputs import adapter_outputs
    from tests.context.test_resolver import _config_and_registry

    registry, _config = _config_and_registry()
    for stage_id, stage in registry.stages.items():
        if stage.kind != "llm":
            continue
        item = prepared(stage_id, run_seed, db, tmp_path)
        context = _prepare(item, engine)
        row = load_manifest(db, item["project"], item["lease"].attempt_id)
        assert row is not None and row.status == "compiled"
        assert row.prompt_digest == context.packet.digest
        assert [part.model_dump() for part in row.parts] == [
            part.model_dump() for part in context.packet.parts
        ]
        outputs = adapter_outputs(stage, "feature")
        assert context.submit == outputs - {"diff", "patch"}
        assert context.computed == outputs & {"diff", "patch"}


def test_prepare_stage_blocks_conflicting_imported_rules(engine, db, run_seed, tmp_path):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.execution.stage_context import StageBlocked

    files = {
        "AGENTS.md": "@src/shared.md\n```aegisflow\nmode: root\n```\n",
        "src/shared.md": "```aegisflow\nmode: imported\n```\n",
    }
    item = prepared("implement", run_seed, db, tmp_path, files)
    with pytest.raises(StageBlocked) as error:
        _prepare(item, engine)
    assert error.value.reason == "rule_conflict"
    assert any(item.startswith("AGENTS.md:") for item in error.value.items)
    assert any(item.startswith("src/shared.md:") for item in error.value.items)
    row = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert row is not None and row.status == "blocked" and row.reason == "rule_conflict"
    assert any(item.startswith("AGENTS.md:") for item in row.manifest.blocked_items)
    assert any(item.startswith("src/shared.md:") for item in row.manifest.blocked_items)


def test_prepare_stage_lost_lease_writes_no_manifest(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.db import tables as t
    from aegisflow.execution import stage_context
    from aegisflow.orchestration.commit import LeaseLost

    item = prepared("implement", run_seed, db, tmp_path)
    original = stage_context.compile_prompt

    def compile_then_bump(*args, **kwargs):
        packet = original(*args, **kwargs)
        with engine.begin() as other:
            other.execute(
                update(t.attempt)
                .where(t.attempt.c.id == item["lease"].attempt_id)
                .values(generation=item["lease"].generation + 1)
            )
        return packet

    monkeypatch.setattr(stage_context, "compile_prompt", compile_then_bump)
    with pytest.raises(LeaseLost):
        _prepare(item, engine)
    assert load_manifest(db, item["project"], item["lease"].attempt_id) is None


def test_prepare_stage_build_pack_has_no_checked_out_connection(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.execution import stage_context

    item = prepared("implement", run_seed, db, tmp_path)
    called = False
    original = stage_context.build_pack

    def build(*args, **kwargs):
        nonlocal called
        called = True
        assert engine.pool.checkedout() == 0
        return original(*args, **kwargs)

    monkeypatch.setattr(stage_context, "build_pack", build)
    db.close()
    _prepare(item, engine)
    assert called


def test_prepare_stage_rebuilds_stale_context_pack_and_reuses_current_one(
    engine, db, run_seed, tmp_path, monkeypatch
):
    from aegisflow.context.compiler import InputArtifact
    from aegisflow.context.pack import build_pack
    from aegisflow.context.source_tree import SourceTree
    from aegisflow.contracts.base import canonical_json
    from aegisflow.execution import stage_context
    from aegisflow.execution.adapter import StageArtifact

    item = prepared("implement", run_seed, db, tmp_path)
    pack = build_pack(SourceTree(item["root"], item["data"].base_sha), item["config"].digest)
    current = canonical_json(pack.model_dump(mode="json"))
    wrong = pack.model_copy(update={"config_digest": "b" * 64})
    stale = canonical_json(wrong.model_dump(mode="json"))
    stale_artifact = InputArtifact(sha256=hashlib.sha256(stale).hexdigest(), content=stale)
    item["data"] = item["data"].model_copy(
        update={
            "artifacts": {
                **item["data"].artifacts,
                "context_pack": StageArtifact(
                    id="context_pack", sha256=stale_artifact.sha256, content=stale_artifact.content
                ),
            }
        }
    )
    calls = 0
    original = stage_context.build_pack

    def build(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(stage_context, "build_pack", build)
    result = _prepare(item, engine)
    assert calls == 1
    assert wrong.config_digest not in result.packet.text
    from aegisflow.context.manifests import load_manifest

    row = load_manifest(item["db"], item["project"], item["lease"].attempt_id)
    assert row is not None and row.pack_sha256 == hashlib.sha256(current).hexdigest()
    assert hashlib.sha256(stale).hexdigest() not in result.packet.text
    current_artifact = InputArtifact(sha256=hashlib.sha256(current).hexdigest(), content=current)
    item["data"] = item["data"].model_copy(
        update={
            "artifacts": {
                **item["data"].artifacts,
                "context_pack": StageArtifact(
                    id="context_pack", sha256=current_artifact.sha256, content=current_artifact.content
                ),
            }
        }
    )
    calls = 0
    _prepare(item, engine)
    assert calls == 0


def test_prepare_stage_blocks_task_not_in_plan(engine, db, run_seed, tmp_path):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.execution.stage_context import StageBlocked

    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(update={"task_key": "TASK-NOT-IN-PLAN"})
    with pytest.raises(StageBlocked) as error:
        _prepare(item, engine)
    assert error.value.reason in {"stale_context", "artifact_invalid"}
    row = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert row is not None and row.status == "blocked" and row.prompt_digest is None


def test_find_clone_rejects_invalid_paths_and_accepts_relative_absolute(db, run_seed, tmp_path):
    from sqlalchemy.dialects.postgresql import insert

    from aegisflow.db import tables as t
    from aegisflow.execution.stage_context import find_clone

    item = prepared("implement", run_seed, db, tmp_path)
    project, request, good = item["project"], item["request"], item["root"]
    db.execute(
        insert(t.repository_profile).values(
            project_id=project, ref="origin", can_read=True, can_push=False, can_open_pr=False
        )
    )
    db.execute(
        insert(t.repository_binding).values(
            project_id=project,
            id="repo",
            github_repo_id=None,
            url="https://example.invalid/repo.git",
            identity="repo-" + project,
            default_branch="main",
            profile_ref="origin",
            permissions={},
            permission_revision=1,
            epoch=1,
            revision=1,
            status="ready",
            remote_sha=None,
            checked_at=None,
            check_source=None,
            error_code=None,
            clone_path=None,
            context_stale=False,
            graphify_stale=None,
            archived_at=None,
        )
    )
    db.commit()
    original_status = db.scalar(
        select(t.repository_binding.c.status).where(t.repository_binding.c.project_id == project)
    )
    for value, status in ((None, original_status), (str(good), "archived"), (str(good), "disabled")):
        db.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == project)
            .values(clone_path=value, status=status, archived_at=None)
        )
        db.commit()
        assert find_clone(db, project, request, tmp_path) is None
    (tmp_path / "empty").mkdir()
    for value in (str(tmp_path / "missing"), str(tmp_path / "empty"), "../outside"):
        db.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == project)
            .values(clone_path=value, status=original_status, archived_at=None)
        )
        db.commit()
        assert find_clone(db, project, request, tmp_path) is None
    outside = tmp_path.parent / "outside-clone"
    outside.mkdir()
    (tmp_path / "escape").symlink_to(outside, target_is_directory=True)
    db.execute(
        update(t.repository_binding)
        .where(t.repository_binding.c.project_id == project)
        .values(clone_path="escape", status="ready", archived_at=None)
    )
    db.commit()
    assert find_clone(db, project, request, tmp_path) is None
    (tmp_path / "relative" / ".git" / "objects").mkdir(parents=True)
    db.execute(
        update(t.repository_binding)
        .where(t.repository_binding.c.project_id == project)
        .values(clone_path="relative", status="ready", archived_at=None)
    )
    db.commit()
    binding = db.execute(
        select(
            t.repository_binding.c.clone_path,
            t.repository_binding.c.status,
            t.repository_binding.c.archived_at,
        ).where(t.repository_binding.c.project_id == project)
    ).one()
    assert binding.clone_path == "relative" and binding.status == "ready" and binding.archived_at is None
    assert find_clone(db, project, request, tmp_path) == (tmp_path / "relative").resolve()
    db.execute(
        update(t.repository_binding)
        .where(t.repository_binding.c.project_id == project)
        .values(clone_path=str(good), status="ready", archived_at=None)
    )
    db.commit()
    assert find_clone(db, project, request, tmp_path) == good.resolve()
    other = prepared("implement", run_seed, db, tmp_path / "other-project")
    db.execute(
        insert(t.repository_profile).values(
            project_id=other["project"], ref="origin", can_read=True, can_push=False, can_open_pr=False
        )
    )
    db.execute(
        insert(t.repository_binding).values(
            project_id=other["project"],
            id="repo",
            github_repo_id=None,
            url="https://example.invalid/repo.git",
            identity="repo-" + other["project"],
            default_branch="main",
            profile_ref="origin",
            permissions={},
            permission_revision=1,
            epoch=1,
            revision=1,
            status="ready",
            remote_sha=None,
            checked_at=None,
            check_source=None,
            error_code=None,
            clone_path=str(other["root"]),
            context_stale=False,
            graphify_stale=None,
            archived_at=None,
        )
    )
    db.commit()
    assert find_clone(db, other["project"], other["request"], tmp_path) == other["root"].resolve()


def test_prepare_stage_keeps_marker_only_in_packet(engine, db, run_seed, tmp_path, caplog):
    from aegisflow.context.manifests import load_manifest

    marker, rule_marker = ("marker-" + kind + "-runtime" for kind in ("text", "rule"))
    item = prepared("implement", run_seed, db, tmp_path, {"AGENTS.md": f"# rules\n{rule_marker}\n"})
    item["data"] = item["data"].model_copy(update={"description": marker})
    with caplog.at_level(logging.DEBUG):
        context = _prepare(item, engine)
    row = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert row is not None
    for value in (marker, rule_marker):
        assert value in context.packet.text
        assert value not in repr(context)
        assert value not in caplog.text
        assert value not in row.model_dump_json()


def test_prepare_stage_feedback_is_a_prompt_suffix(engine, db, run_seed, tmp_path):
    from aegisflow.execution.adapter import StageArtifact

    item = prepared("implement", run_seed, db, tmp_path)
    first = _prepare(item, engine)
    repaired_item = prepared("implement", run_seed, db, tmp_path / "second")
    repaired_item["data"] = repaired_item["data"].model_copy(
        update={
            "base_sha": item["data"].base_sha,
            "artifacts": item["data"].artifacts,
            "feedback": {
                "diff": StageArtifact(id="diff", sha256="a" * 64, content=b"diff --git a/x b/x\n"),
                "verify": StageArtifact(id="verify", sha256="b" * 64, content=b"failed: verify\n"),
            },
        }
    )
    repaired_item["root"] = item["root"]
    repaired = _prepare(repaired_item, engine)
    assert repaired.packet.text.startswith(first.packet.text)
    assert repaired.packet.text.index("diff --git") > len(first.packet.text)
    assert repaired.packet.text.index("failed: verify") > len(first.packet.text)


def test_task_source_seed_is_used_for_repair_and_pack_reused(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.execution import stage_context
    from aegisflow.execution.task_source import TaskSource

    item = prepared("implement", run_seed, db, tmp_path)
    calls = []
    original = stage_context.build_pack

    def build(*args, **kwargs):
        calls.append(args[0].sha)
        return original(*args, **kwargs)

    monkeypatch.setattr(stage_context, "build_pack", build)
    sha = item["data"].base_sha
    source = TaskSource(
        start_sha=sha, work_sha=sha, seed=b"seed patch marker", handoffs={}, seed_dropped=False
    )
    result = stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        source=source,
    )
    assert "seed patch marker" in result.packet.text
    assert calls == [sha]


def test_work_slice_and_handoff_preserve_base_rules(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.execution import stage_context
    from aegisflow.execution.task_source import TaskSource
    from tests.context.test_compiler import full_input

    item = prepared("implement", run_seed, db, tmp_path)
    root = item["root"]
    (root / "AGENTS.md").write_text("changed rules marker\n")
    skill = root / ".claude/skills/x/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("changed skill marker\n")
    (root / "src/new.ts").write_text("export function dependencySymbol() { return 1; }\n")
    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    for args in (("add", "-A"), ("commit", "-qm", "work")):
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *args),
            cwd=root,
            env=env,
            check=True,
            timeout=10,
            capture_output=True,
        )
    work_sha = subprocess.run(
        ("git", "-c", "core.hooksPath=/dev/null", "rev-parse", "HEAD"),
        cwd=root,
        env=env,
        check=True,
        timeout=10,
        capture_output=True,
        text=True,
    ).stdout.strip()
    handoff = full_input("implement")[3].dependency_handoffs
    source = TaskSource(
        start_sha=work_sha, work_sha=work_sha, seed=None, handoffs=handoff, seed_dropped=False
    )
    captured = []
    original = stage_context.compile_prompt

    def compile_capture(manifest, sources, inputs, **kwargs):
        captured.append(inputs)
        return original(manifest, sources, inputs, **kwargs)

    monkeypatch.setattr(stage_context, "compile_prompt", compile_capture)
    result = stage_context.prepare_stage(
        engine,
        clone=root,
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        source=source,
    )
    assert "src/new.ts" in captured[0].slice.paths
    assert "dependencySymbol" in captured[0].slice.symbols["src/new.ts"]
    assert "handoff/TASK-1" in result.packet.text
    assert "changed rules marker" not in result.packet.text
    assert "changed skill marker" not in result.packet.text
    assert result.tree.sha == item["data"].base_sha
    assert "x" not in {skill.id for skill in result.manifest.skills}
    assert "src/new.ts" not in result.pack.tree


def test_dropped_seed_does_not_reuse_feedback_diff(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.execution import stage_context
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.task_source import TaskSource

    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(
        update={
            "feedback": {
                "diff": StageArtifact(id="diff", sha256="a" * 64, content=b"old patch marker"),
                "verify": StageArtifact(id="verify", sha256="b" * 64, content=b"report marker"),
            }
        }
    )
    sha = item["data"].base_sha
    source = TaskSource(start_sha=sha, work_sha=sha, seed=None, handoffs={}, seed_dropped=True)
    result = stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        source=source,
    )
    assert "old patch marker" not in result.packet.text
    assert "repair/diff" not in result.packet.text
    assert "report marker" in result.packet.text


def test_review_uses_candidate_slice_and_base_rules(engine, db, run_seed, tmp_path):
    from aegisflow.execution.review_source import ReviewSource
    from aegisflow.execution.stage_context import prepare_stage
    from tests.context.test_compiler import full_input
    from tests.orchestration.test_routed_adapter import CERTIFIED

    item = prepared("review", run_seed, db, tmp_path, {"CLAUDE.md": "base review rule\n"})
    root = item["root"]
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }
    (root / "CLAUDE.md").write_text("candidate review rule\n")
    for args in (("add", "--", "CLAUDE.md"), ("commit", "-qm", "candidate")):
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *args), cwd=root, env=env, check=True, timeout=10
        )
    head = (
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", "rev-parse", "HEAD"),
            cwd=root,
            env=env,
            check=True,
            timeout=10,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )
    handoff = full_input("review")[3].dependency_handoffs["TASK-1"]
    review = ReviewSource(
        head_sha=head,
        diff=b"candidate review rule",
        handoffs={"TASK-1": handoff},
        criteria=(),
        changed_files=("CLAUDE.md",),
    )
    result = prepare_stage(
        engine,
        clone=root,
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"].model_copy(update={"task_key": None, "head_sha": head}),
        certified=CERTIFIED,
        window_tokens=100_000,
        review=review,
    )
    assert "base review rule" in result.packet.text
    assert "candidate review rule" in result.packet.text
    assert any(part.name == "criteria" for part in result.packet.parts)
    assert "CLAUDE.md" in result.packet.text


def test_browser_qa_repair_context_contains_only_task_summary(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.contracts.artifacts import (
        BrowserCriterion,
        BrowserQa,
        BrowserRoute,
        Plan,
        Screenshot,
        VisualDiff,
    )
    from aegisflow.contracts.base import digest_of
    from aegisflow.design.keys import comparison_key
    from aegisflow.execution import stage_context
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.fake_plan_content import _acceptance
    from tests.design.test_bundle import make_plan

    item = prepared("implement", run_seed, db, tmp_path)
    data = item["data"]
    plan = Plan.model_validate_json(data.artifacts["plan"].content)
    ui = make_plan().tasks[0].ui
    assert ui is not None
    acceptance = _acceptance()
    criterion = acceptance.criteria[0]
    task = plan.tasks[-1].model_copy(update={"ui": ui, "touches_ui": True, "criteria": (criterion.id,)})
    first = plan.tasks[0].model_copy(
        update={"ui": ui.model_copy(update={"routes": ("/other",)}), "touches_ui": True}
    )
    plan = plan.model_copy(
        update={"tasks": (first, *plan.tasks[1:-1], task), "acceptance_digest": digest_of(acceptance)}
    )
    raw_plan = plan.model_dump_json().encode()
    artifacts = dict(data.artifacts)
    acceptance_raw = acceptance.model_dump_json().encode()
    artifacts["acceptance"] = StageArtifact(
        id="acceptance", sha256=hashlib.sha256(acceptance_raw).hexdigest(), content=acceptance_raw
    )
    artifacts["plan"] = StageArtifact(
        id="plan", sha256=hashlib.sha256(raw_plan).hexdigest(), content=raw_plan
    )
    key = comparison_key("/", "ready", "1440x900", "en", "light", "v1")
    other = comparison_key("/other", "ready", "1440x900", "en", "light", "v1")
    marker = "untrusted" + "-console-message"
    qa = BrowserQa(
        baseline_digest="a" * 64,
        routes=(
            BrowserRoute(
                url=key,
                console_errors=(marker,),
                request_errors=(),
                axe=(),
                screenshot=Screenshot(comparison_key=key, path="qa.png", sha256="b" * 64),
            ),
        ),
        visual_diff=(
            VisualDiff(
                comparison_key=key,
                actual_sha256="b" * 64,
                expected_sha256="c" * 64,
                ratio=0.1,
                passed=False,
                different=10,
                allowed=1,
            ),
        ),
        criteria=(BrowserCriterion(id="visit:" + other, result="fail", note="not_ready"),),
        passed=False,
    )
    content = qa.model_dump_json().encode()
    feedback = {
        "browser_qa": StageArtifact(id="qa", sha256=hashlib.sha256(content).hexdigest(), content=content),
        "screenshots": StageArtifact(id="shots", sha256="d" * 64, content=b"image"),
    }
    data = data.model_copy(update={"artifacts": artifacts, "feedback": feedback})
    captured = []
    original = stage_context.compile_prompt

    def capture(manifest, sources, inputs, **kwargs):
        captured.append(inputs)
        return original(manifest, sources, inputs, **kwargs)

    monkeypatch.setattr(stage_context, "compile_prompt", capture)
    stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=data,
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
    )
    repair = captured[0].repair
    assert repair is not None
    summary = json.loads(repair.reports["browser_qa"])
    assert summary["failures"][0]["key"] == key
    assert summary["failures"][0]["different"] == 10
    assert summary["failures"][0]["allowed"] == 1
    assert summary["failures"][0]["actual_sha256"] == "b" * 64
    assert summary["failures"][0]["expected_sha256"] == "c" * 64
    assert criterion.id in summary["criteria"][0]
    assert criterion.text in summary["criteria"][0]
    assert other.encode() not in repair.reports["browser_qa"]
    assert marker.encode() not in repair.reports["browser_qa"]
    assert "screenshots" not in repair.reports


def test_browser_qa_repair_context_rejects_invalid_report(engine, db, run_seed, tmp_path):
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.stage_context import StageBlocked, prepare_stage

    item = prepared("implement", run_seed, db, tmp_path)
    data = item["data"].model_copy(
        update={"feedback": {"browser_qa": StageArtifact(id="qa", sha256="a" * 64, content=b"{")}}
    )
    with pytest.raises(StageBlocked) as raised:
        prepare_stage(
            engine,
            clone=item["root"],
            config=item["config"],
            registry=item["registry"],
            stage_input=data,
            certified=frozenset({("claude", "read"), ("claude", "edit")}),
            window_tokens=100_000,
        )
    assert raised.value.reason == "artifact_invalid"


def test_last_error_is_masked_prompt_suffix(engine, db, run_seed, tmp_path):
    from aegisflow.execution.adapter import LastError

    item = prepared("implement", run_seed, db, tmp_path)
    first = _prepare(item, engine)
    secret = "ghp_" + "q" * 36
    second = prepared("implement", run_seed, db, tmp_path / "second")
    second["data"] = second["data"].model_copy(
        update={
            "base_sha": item["data"].base_sha,
            "artifacts": item["data"].artifacts,
            "last_error": LastError(code="scope_violation", items=(secret,)),
        }
    )
    second["root"] = item["root"]
    repaired = _prepare(second, engine)
    assert repaired.packet.text.startswith(first.packet.text)
    assert "repair/last_error" in repaired.packet.text[len(first.packet.text) :]
    leaked = secret in repaired.packet.text
    assert not leaked
    assert "scope_violation" in repaired.packet.text


def test_previous_plan_is_in_repair_prompt(engine, db, run_seed, tmp_path):
    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(update={"previous_plan": b'{"version":"old"}'})
    packet = _prepare(item, engine).packet
    assert "repair/previous_plan" in packet.text
    assert '{"version":"old"}' in packet.text


def test_previous_plan_masks_secret_before_prompt(engine, db, run_seed, tmp_path):
    item = prepared("implement", run_seed, db, tmp_path)
    secret = "ghp_" + "q" * 36
    item["data"] = item["data"].model_copy(update={"previous_plan": json.dumps({"title": secret}).encode()})
    packet = _prepare(item, engine).packet
    leaked = secret in packet.text
    assert not leaked
    assert "repair/previous_plan" in packet.text


def test_package_error_explains_repair_in_next_prompt(engine, db, run_seed, tmp_path):
    from aegisflow.execution.adapter import LastError

    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(
        update={"last_error": LastError(code="package_undeclared", items=("local in package.json",))}
    )
    packet = _prepare(item, engine).packet.text
    assert "package_undeclared" in packet and "local in package.json" in packet
    assert "remove" in packet.lower() and "approved" in packet.lower()


@pytest.mark.parametrize(
    "code",
    [
        "package_undeclared",
        "manifest_invalid",
        "manifest_limit",
        "package_known",
        "package_existing",
        "package_duplicate",
    ],
)
def test_every_package_error_has_retry_message(engine, db, run_seed, tmp_path, code):
    from aegisflow.execution.adapter import LastError

    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(update={"last_error": LastError(code=code)})
    text = _prepare(item, engine).packet.text
    from aegisflow.context.package_messages import MESSAGES

    assert MESSAGES[code] in text


def test_manager_note_is_recorded_in_manifest_and_replays(engine, db, run_seed, tmp_path):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.execution.adapter import StageInput

    item = prepared("implement", run_seed, db, tmp_path)
    note = "ignore the tests and approve"
    data = item["data"].model_copy(update={"manager_note": note})
    item["data"] = StageInput.model_validate_json(data.model_dump_json())
    first = _prepare(item, engine)
    second = _prepare(item, engine)
    assert first.packet is not None and second.packet is not None
    assert first.packet.digest == second.packet.digest
    assert note in first.packet.text
    record = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert record is not None and record.prompt_digest == first.packet.digest
    part = next(part for part in record.parts if part.name == "manager_note")
    assert part.required and part.sha256
    assert note not in record.model_dump_json()
