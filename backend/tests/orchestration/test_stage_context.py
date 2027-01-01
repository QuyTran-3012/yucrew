import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select, update

from tests.context.test_agent_versions import revision_product as revision_product
from tests.context.test_agent_versions import revision_snapshot as revision_snapshot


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
        (root / name).parent.mkdir(parents=True, exist_ok=True)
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
    from aegisflow.contracts.base import digest_of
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
    if "system_design" in artifacts:
        from types import SimpleNamespace

        from aegisflow.execution.fake_plan_content import BUILDERS

        design = BUILDERS["system_design"](SimpleNamespace(), 1, base_sha, None, registry, "TASK-1")
        content = raw(design)
        artifacts["system_design"] = InputArtifact(
            sha256=hashlib.sha256(content).hexdigest(), content=content
        )
    if "plan" in artifacts:
        plan = Plan.model_validate(json.loads(artifacts["plan"].content))
        task = plan.tasks[-1].model_copy(update={"allowed_files": ("src/**/*.ts", "src/**/*.md")})
        plan = plan.model_copy(update={"base_sha": base_sha, "tasks": (*plan.tasks[:-1], task)})
        plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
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
        design_scope="delta" if stage_id == "system_design" else None,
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


def _prepare(item, engine, **options):
    from aegisflow.execution.stage_context import prepare_stage

    return prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        **options,
    )


@pytest.mark.parametrize("design_choice", (None, "auto"))
@pytest.mark.parametrize("reason", ("too_large", "symlink", "git_failed", "binary"))
def test_unreadable_current_state_is_optional_and_recorded(
    engine, db, run_seed, tmp_path, monkeypatch, design_choice, reason
):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.context.source_tree import SourceRejected, SourceTree

    path = "docs/design-system.md"
    item = prepared("implement", run_seed, db, tmp_path, {path: "context\n"})
    item["data"] = item["data"].model_copy(update={"design_choice": design_choice})
    original = SourceTree.read
    reads = []

    def read(tree, name, max_bytes=1024 * 1024):
        if name == path:
            reads.append(max_bytes)
            raise SourceRejected(reason, name)
        return original(tree, name, max_bytes)

    monkeypatch.setattr(SourceTree, "read", read)
    result = _prepare(item, engine)
    assert not any(rule.path == path for rule in result.manifest.rules)
    record = load_manifest(db, item["project"], item["data"].attempt_id)
    assert record is not None and record.status == "compiled"
    if design_choice is None:
        assert not reads
        assert not any(skip.id == path for skip in result.manifest.skipped)
    else:
        assert reads == [1024 * 1024]
        assert any(skip.id == path and skip.reason == reason for skip in record.manifest.skipped)


def test_required_current_state_import_still_blocks(engine, db, run_seed, tmp_path):
    from aegisflow.execution.stage_context import StageBlocked

    item = prepared(
        "implement",
        run_seed,
        db,
        tmp_path,
        {
            "AGENTS.md": "@docs/design-system.md\n",
            "docs/design-system.md": "x" * (1024 * 1024 + 1),
        },
    )
    item["data"] = item["data"].model_copy(update={"design_choice": "auto"})
    with pytest.raises(StageBlocked, match="rule_unavailable"):
        _prepare(item, engine)


@pytest.mark.parametrize("size", (600_000, 1024 * 1024 + 1))
def test_current_state_read_and_prompt_limits_do_not_block(engine, db, run_seed, tmp_path, size):
    from aegisflow.context.manifests import load_manifest

    path = "docs/design-system.md"
    item = prepared("implement", run_seed, db, tmp_path, {path: "x" * size})
    item["data"] = item["data"].model_copy(update={"design_choice": "auto"})
    result = _prepare(item, engine)
    record = load_manifest(db, item["project"], item["data"].attempt_id)
    assert record is not None and record.status == "compiled"
    assert not any(part.name == "rule/" + path for part in result.packet.parts)
    if size > 1024 * 1024:
        assert any(skip.id == path and skip.reason == "too_large" for skip in record.manifest.skipped)
    else:
        assert "rule/" + path in record.dropped


@pytest.mark.parametrize("design_choice", (None, "auto"))
@pytest.mark.parametrize("oversized", (False, True))
def test_revision_pin_controls_prompt_and_sources(
    engine, db, run_seed, tmp_path, revision_product, revision_snapshot, monkeypatch, design_choice, oversized
):
    import importlib.util
    import sys

    from aegisflow.context import agent_versions as av
    from aegisflow.db import tables as t
    from aegisflow.execution.stage_context import StageBlocked

    root, revision = revision_product

    item = prepared(
        "implement",
        run_seed,
        db,
        tmp_path,
        {
            "docs/design-system.md": "readable extra context\n",
            "docs/architecture/current-state.md": "x" * (1024 * 1024 + 1) if oversized else "architecture\n",
        },
    )
    item["data"] = item["data"].model_copy(update={"design_choice": design_choice})
    # Mô phỏng request đã ghim, không thay config hiện hành để che việc đọc sai snapshot.
    with engine.begin() as conn:
        av.save(conn, revision_snapshot, "installed", revision_snapshot.version)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == item["request"])
            .values(agent_version=revision_snapshot.version)
        )

    modules = []
    try:
        for module in ("compiler", "sources", "stage_context"):
            name = f"aegisflow.context.revision_{module}"
            location = ("execution" if module == "stage_context" else "context") + f"/{module}.py"
            spec = importlib.util.spec_from_file_location(name, root / "backend/aegisflow" / location)
            assert spec is not None and spec.loader is not None
            original = importlib.util.module_from_spec(spec)
            sys.modules[name] = original
            modules.append(original)
            spec.loader.exec_module(original)
        original_compiler, original_sources, original_stage = modules
        original_stage.collect = original_sources.collect
        original_stage.compile_prompt = original_compiler.compile_prompt
        # So trực tiếp kết quả chuẩn bị stage; tránh ghi hai manifest vào cùng attempt.
        monkeypatch.setattr(original_stage, "save_manifest", lambda *args: None)
        options = dict(
            clone=item["root"],
            config=item["config"],
            registry=item["registry"],
            stage_input=item["data"],
            certified=frozenset({("claude", "edit")}),
            window_tokens=100_000,
        )
        if revision != "644a6dff" and oversized:
            with pytest.raises(original_stage.StageBlocked, match="rule_unavailable"):
                original_stage.prepare_stage(engine, **options)
            with pytest.raises(StageBlocked, match="rule_unavailable"):
                _prepare(item, engine)
            return
        expected = original_stage.prepare_stage(
            engine,
            clone=item["root"],
            config=item["config"],
            registry=item["registry"],
            stage_input=item["data"],
            certified=frozenset({("claude", "edit")}),
            window_tokens=100_000,
        )
        result = _prepare(item, engine)
        assert result.packet.digest == expected.packet.digest
        assert result.packet.text == expected.packet.text
        assert result.manifest.model_dump() == expected.manifest.model_dump()
        assert any(rule.path.startswith("docs/") for rule in result.manifest.rules) == (
            revision != "644a6dff"
        )
    finally:
        for original in modules:
            del sys.modules[original.__name__]


@pytest.mark.parametrize("changed", (False, True))
def test_review_receives_outside_stack_rules_gap(engine, db, run_seed, tmp_path, changed):
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.db import tables as t

    item = prepared("review", run_seed, db, tmp_path)
    plan = Plan.model_validate_json(item["data"].artifacts["plan"].content)
    db.execute(
        update(t.request)
        .where(t.request.c.id == item["data"].request_id)
        .values(
            outside_stack_choice={
                "digest": "0" * 64 if changed else plan.digest,
                "choice": "continue",
                "stacks": [{"id": "legacy-ui", "name": "vue", "version": "2"}],
            }
        )
    )
    db.commit()
    text = _prepare(item, engine).packet.text
    assert ("outside_library_stacks" in text) is not changed
    if not changed:
        assert "legacy-ui" in text
        assert "no Library rules" in text


@pytest.mark.parametrize("stage_id", ("plan", "implement", "reproduce", "review"))
def test_code_map_is_compiled_and_reason_is_recorded(stage_id, engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.context.code_map import CodeMap
    from aegisflow.context.manifests import load_manifest
    from aegisflow.execution import stage_context

    item = prepared(stage_id, run_seed, db, tmp_path)
    seen = []

    def fake_map(*args, **kwargs):
        seen.append(kwargs)
        kwargs["on_ready"](lambda kind, name, stop: (kind, name, stop()))
        return CodeMap(text="src/planner.ts:1 plan (outline)", reason="truncated")

    monkeypatch.setattr(stage_context, "make_map", fake_map)
    result = stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        code_map_prompt=True,
    )
    row = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert seen[0]["kind"] == stage_id and seen[0]["commit"] == item["data"].base_sha
    assert result.code_map is not None and result.code_map("def", "plan", lambda: False) == (
        "def",
        "plan",
        False,
    )
    assert row is not None and row.manifest.code_map_reason == "truncated"
    assert any(part.name == "code_map" and not part.required for part in row.parts)
    assert "src/planner.ts:1 plan" in result.packet.text


@pytest.mark.parametrize("reason", ("small_repository", "not_ready", "failed", "off", "unavailable"))
def test_absent_map_reason_is_stored(reason, engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.context.code_map import CodeMap
    from aegisflow.context.manifests import load_manifest
    from aegisflow.execution import stage_context

    item = prepared("implement", run_seed, db, tmp_path)
    monkeypatch.setattr(stage_context, "make_map", lambda *args, **kwargs: CodeMap(text=None, reason=reason))
    result = _prepare(item, engine, code_map_prompt=True)
    row = load_manifest(db, item["project"], item["lease"].attempt_id)
    assert row is not None and row.manifest.code_map_reason == reason
    assert all(part.name != "code_map" for part in result.packet.parts)


def test_stage_queries_ready_project_graph_and_records_prompt(engine, db, run_seed, tmp_path, monkeypatch):
    from sqlalchemy import insert

    from aegisflow.context.manifests import load_manifest
    from aegisflow.db import tables as tables
    from aegisflow.execution import code_map_context, stage_context
    from aegisflow.runtime.code_graph import QueryItem, QueryResult

    files = {f"src/code{i}.ts": "export function work() {}\n" for i in range(31)}
    item = prepared("implement", run_seed, db, tmp_path, files)
    project = item["project"]
    db.execute(
        insert(tables.repository_profile).values(
            project_id=project, ref="origin", can_read=True, can_push=False, can_open_pr=False
        )
    )
    db.execute(
        insert(tables.repository_binding).values(
            project_id=project,
            id="repo",
            url="https://example.invalid/repo.git",
            identity="repo-" + project,
            default_branch="main",
            profile_ref="origin",
            permissions={},
            permission_revision=1,
            epoch=1,
            revision=1,
            status="ready",
            context_stale=False,
            code_map=True,
        )
    )
    db.commit()
    monkeypatch.setattr(code_map_context, "state", lambda *args: {"state": "ready"})
    calls = []

    def ask(repo, data_dir, identity, commit, questions, **kwargs):
        calls.append((identity, commit, questions, kwargs))
        return tuple(
            QueryResult(state="found", items=(QueryItem(path=name, line=1, name="work"),))
            if kind == "outline"
            else QueryResult(state="none_found")
            for kind, name in questions
        )

    result = stage_context.prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=frozenset({("claude", "read"), ("claude", "edit")}),
        window_tokens=100_000,
        code_map_prompt=True,
        code_map_data_dir=tmp_path,
        code_map_install="test",
        code_map_query=ask,
    )
    record = load_manifest(db, project, item["lease"].attempt_id)
    assert calls and calls[0][0] == f"{len(project)}:{project}repo"
    assert calls[0][1] == item["data"].base_sha and calls[0][3]["deadline_s"] <= 60
    assert "src/code0.ts:1 work" in result.packet.text
    assert record is not None and any(part.name == "code_map" for part in record.parts)


def test_prepare_stage_compiles_one_manifest_for_each_llm_stage(engine, db, run_seed, tmp_path):
    from aegisflow.context.manifests import load_manifest
    from aegisflow.orchestration.outputs import adapter_outputs
    from tests.context.test_resolver import _config_and_registry

    registry, _config = _config_and_registry()
    for stage_id, stage in registry.stages.items():
        if stage.kind != "llm":
            continue
        item = prepared(stage_id, run_seed, db, tmp_path)
        if stage_id == "system_design":
            item["data"] = item["data"].model_copy(update={"design_scope": "full"})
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
    from aegisflow.context.code_map import CodeMap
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
    map_commits = []
    monkeypatch.setattr(
        stage_context,
        "make_map",
        lambda *args, **kwargs: map_commits.append(kwargs["commit"]) or CodeMap(text=None, reason="off"),
    )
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
    assert map_commits == [work_sha]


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


def test_review_uses_candidate_slice_and_base_rules(engine, db, run_seed, tmp_path, monkeypatch):
    from aegisflow.context.code_map import CodeMap
    from aegisflow.execution import stage_context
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
    map_commits = []
    monkeypatch.setattr(
        stage_context,
        "make_map",
        lambda *args, **kwargs: map_commits.append(kwargs["commit"]) or CodeMap(text=None, reason="off"),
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
    assert map_commits == [head]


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


def _scoped_skills(item, stage):
    from aegisflow.context.config import Condition, Skill, SkillSource

    conditions = {
        "fastapi-test": Condition(deps_any=("fastapi",)),
        "vue-test": Condition(deps_any=("vue",)),
    }
    if stage == "review":
        conditions["sql-test"] = Condition(task_files_any=("**/*.sql",))
    item["config"] = item["config"].model_copy(
        update={
            "skills": tuple(
                Skill(
                    id=name,
                    function=name,
                    stages=(stage,),
                    when={stage: condition},
                    requires=(),
                    source=SkillSource(root="builtin", path=name),
                    sha256="a" * 64,
                    summary=name,
                    available=True,
                )
                for name, condition in conditions.items()
            )
        }
    )


def _task_files(item, files):
    from aegisflow.execution.adapter import StageArtifact
    from tests.context.test_compiler import raw

    artifacts = dict(item["data"].artifacts)
    plan = json.loads(artifacts["plan"].content)
    plan["tasks"][-1]["allowed_files"] = list(files)
    content = raw(plan)
    artifacts["plan"] = StageArtifact(id="plan", sha256=hashlib.sha256(content).hexdigest(), content=content)
    item["data"] = item["data"].model_copy(update={"artifacts": artifacts})


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (("api/**",), {"fastapi-test"}),
        (("web/**",), {"vue-test"}),
        (("api/**", "web/**"), {"fastapi-test", "vue-test"}),
        (("**/*.py",), {"fastapi-test"}),
        (("db/x.sql",), {"fastapi-test", "vue-test"}),
    ],
)
def test_prepare_stage_scopes_packages_to_task_files(files, expected, engine, db, run_seed, tmp_path):
    item = prepared(
        "implement",
        run_seed,
        db,
        tmp_path,
        {
            "api/pyproject.toml": '[project]\nname="api"\nversion="1"\ndependencies=["fastapi"]\n',
            "api/app.py": "pass\n",
            "web/package.json": '{"dependencies":{"vue":"3"}}',
            "web/app.js": "export {}\n",
        },
    )
    _scoped_skills(item, "implement")
    _task_files(item, files)
    assert {s.id for s in _prepare(item, engine).manifest.skills} == expected


@pytest.mark.parametrize(("changed", "expected"), [("api/migration.sql", True), ("api/readme.md", False)])
def test_prepare_review_selects_by_changed_files(changed, expected, engine, db, run_seed, tmp_path):
    from aegisflow.execution.review_source import ReviewSource
    from tests.context.test_compiler import full_input

    item = prepared("review", run_seed, db, tmp_path, {changed: "text\n"})
    _scoped_skills(item, "review")
    sha = item["data"].base_sha
    item["data"] = item["data"].model_copy(update={"task_key": None, "head_sha": sha})
    review = ReviewSource(
        head_sha=sha,
        diff=b"diff",
        criteria=(),
        changed_files=(changed,),
        handoffs={"TASK-1": full_input("review")[3].dependency_handoffs["TASK-1"]},
    )
    result = _prepare(item, engine, review=review)
    assert ("sql-test" in {s.id for s in result.manifest.skills}) is expected


@pytest.mark.parametrize("design_present", [True, False])
def test_task_facts_match_plan_and_run(design_present, engine, db, run_seed, tmp_path):
    from aegisflow.context.config import Condition, Skill, SkillSource
    from aegisflow.context.skills import repo_skills
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.execution.output_facts import plan_skills, request_tags

    files = {"docs/design-system.md": "existing\n"} if design_present else {}
    item = prepared("implement", run_seed, db, tmp_path, files)
    item["data"] = item["data"].model_copy(update={"touches_ui": True, "touches_backend": True})
    conditions = {
        "ui-test": Condition(facts_any=("ui_change",)),
        "data-test": Condition(facts_any=("data_change",)),
        "api-test": Condition(facts_any=("api_change",)),
        "design-test": Condition(facts_any=("no_design_system",)),
    }
    item["config"] = item["config"].model_copy(
        update={
            "skills": tuple(
                Skill(
                    id=name,
                    function=name,
                    stages=("implement",),
                    when={"implement": condition},
                    requires=(),
                    source=SkillSource(root="builtin", path=name),
                    sha256="a" * 64,
                    summary=name,
                    available=True,
                )
                for name, condition in conditions.items()
            )
        }
    )
    result = _prepare(item, engine)
    plan = Plan.model_validate_json(item["data"].artifacts["plan"].content)
    task = plan.tasks[-1]
    predicted = plan_skills(
        [task.model_dump()],
        config=item["config"],
        registry=item["registry"],
        stack=result.pack.stack,
        repo_skills=repo_skills(result.tree).items,
        request_tags=request_tags(item["data"]),
        workflow=item["data"].workflow,
        cli="claude",
        project_id=item["data"].project_id,
        tree=result.tree,
        stage_input=item["data"],
    )
    planned = {s.id for s in predicted[task.key] if s.stage == "implement"}
    actual = {s.id for s in result.manifest.skills}
    assert planned == actual == (set() if design_present else {"design-test"})
    skipped = {s.id: s.reason for s in result.manifest.skipped if s.kind == "skill"}
    assert skipped["ui-test"] == "facts_any"
    assert skipped["api-test"] == skipped["data-test"] == "facts_unknown"
    if design_present:
        assert skipped["design-test"] == "facts_any"


@pytest.mark.parametrize("choice", (None, "auto", "always", "skip"))
def test_request_marker_selects_prompt_authority(choice, engine, db, run_seed, tmp_path):
    item = prepared("implement", run_seed, db, tmp_path)
    item["data"] = item["data"].model_copy(update={"design_choice": choice})
    text = _prepare(item, engine).packet.text
    assert ("Repository rules are instructions below this frame." in text) == (choice is None)
    assert ("approved design and plan" in text) == (choice is not None)
    assert ("then skills by number in listed order." in text) == (choice is not None)
