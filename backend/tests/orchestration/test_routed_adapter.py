import hashlib
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import skill_digest
from aegisflow.context.outputs import OutputRejected
from aegisflow.contracts.artifacts import (
    Acceptance,
    ArtifactError,
    ContextPack,
    DesignDecision,
    Handoff,
    Plan,
    SystemDesign,
    digest_of,
    parse_artifact,
)
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.git import diff_trees, run_git
from aegisflow.execution.adapter import StageArtifact, StageResult
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.quality.repro import refactor_patch_problem
from aegisflow.runtime.checkout import checkout
from aegisflow.runtime.diff import compute_diff
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.settings import Settings
from tests.context.test_agent_versions import product  # noqa: F401
from tests.context.test_resolver import _config_and_registry
from tests.orchestration.test_stage_context import prepared

pytest_plugins = ("tests.runtime.conftest",)

CERTIFIED = frozenset({("claude", "read"), ("claude", "edit")})
HANDOFF = {"decisions": [], "open_questions": [], "tests_added": []}
ACCEPTANCE = {
    "criteria": [
        {
            "id": "AC-NEW",
            "text": "New criterion",
            "how_to_check": "manual",
            "required": True,
            "expected": "yes",
            "scope": "request",
            "manual": {"authorized_actor": "owner", "observation": "look", "receipt_scope": "snapshot"},
        }
    ]
}
PLAN = {
    "tasks": [
        {
            "key": "TASK-1",
            "title": "title",
            "goal": "goal",
            "allowed_files": ["src/**/*.ts"],
            "depends_on": [],
            "tests": [],
            "criteria": ["AC-NEW"],
            "touches_ui": False,
            "touches_backend": False,
            "risk": "low",
        }
    ],
    "required_suites": [],
}


UI_CONFIG = """
build: [npm, run, build]
start: [npm, start]
port: 3000
ready_path: /
locale: en-US
theme: light
timezone: UTC
now: '2026-01-01T00:00:00+00:00'
preview_files: [preview/]
states: {success: {ready: {test_id: ready}}}
"""


def product_root(tmp_path):
    root = tmp_path / "product"
    (root / "config/ui").mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[3] / "config/scripts.yaml", root / "config")
    return root


def stage_for(output):
    registry, _ = _config_and_registry()
    return next(key for key, stage in registry.stages.items() if output in adapter_outputs(stage, "feature"))


@pytest.fixture
def case(engine, db, run_seed, tmp_path, bind_repository, monkeypatch):
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.task_source import TaskSource

    def source(engine, store, *, clone, stage_input):
        return TaskSource(
            start_sha=stage_input.base_sha,
            work_sha=stage_input.base_sha,
            seed=None,
            handoffs={},
            seed_dropped=False,
        )

    monkeypatch.setattr(routed_adapter, "load_task_source", source)

    def make(output="handoff", files=None):
        stage = stage_for(output)
        item_registry, _ = _config_and_registry()
        for name in files or {}:
            if name.startswith(".claude/"):
                (tmp_path / str(len(items)) / stage / name).parent.mkdir(parents=True, exist_ok=True)
        item = prepared(
            stage if item_registry.stages[stage].kind == "llm" else stage_for("handoff"),
            run_seed,
            db,
            tmp_path / str(len(items)),
            files,
        )
        item["data"] = item["data"].model_copy(
            update={
                "stage_id": stage,
                "artifacts": {k: v for k, v in item["data"].artifacts.items() if k != "repro"},
            }
        )
        bind_repository(item["project"], clone_path=str(item["root"]))
        item["output"] = tmp_path / f"out-{len(items)}"
        item["output"].mkdir()
        items.append(item)
        return item

    items = []
    return make


class StubAdapter:
    def __init__(self, operation):
        self.operation = operation

    def run(self, stage_input, output_dir, stop):
        return self.operation(stage_input, output_dir, stop)


class Harness:
    def __init__(self, engine, item, tmp_path, *, edit=True, drafts=None, barrier=None):
        self.item, self.options, self.bases = item, [], []
        self.copies = {}
        self.edit, self.barrier = edit, barrier
        self.drafts = drafts if drafts is not None else {"handoff": HANDOFF}
        self.fake_calls = []
        self.settings = Settings(
            database_url="postgresql://unused", data_dir=tmp_path, execution="claude", claude_account="fake"
        )
        self.fake = StubAdapter(self.fake_run)
        self.adapter = RoutedAdapter(
            engine,
            self.settings,
            item["registry"],
            item["config"],
            store=BlobStore(tmp_path),
            fake=self.fake,
            build=self.build,
            workspace=self.workspace,
            diff=self.diff,
            certified=CERTIFIED,
        )

    def fake_run(self, data, output, stop):
        self.fake_calls.append(data.attempt_id)
        return StageResult(model_called=False)

    def workspace(self, grant, tree, base, *, work=None):
        assert base.name == "base"
        self.bases.append(base)
        checkout(tree, base)
        target = base.parent / "worker"
        if work is None:
            shutil.copytree(base, target)
        else:
            target.mkdir()
            checkout(work, target)
        self.copies[grant.attempt_id] = target
        return Snapshot(volume=grant.attempt_id, tree_digest="a" * 64)

    def diff(self, snapshot, base, allowed_files):
        return compute_diff(base, self.copies[snapshot.volume], allowed_files=allowed_files)

    def build(self, **options):
        self.options.append(options)

        def run(data, output, stop):
            assert options["prompt"](data)
            grant = Grant(
                install_id="fake",
                attempt_id=data.attempt_id,
                request_id=data.request_id,
                generation=data.generation,
                policy_epoch=data.policy_epoch,
                writable=options["allow_write"],
            )
            snapshot = options["workspace"](data, grant)
            if self.barrier:
                self.barrier.wait(timeout=10)
            if self.edit:
                path = self.copies[data.attempt_id] / "src/planner.ts"
                path.write_text(data.attempt_id + "\n")
            box = options["outputs"](data)
            for kind, draft in self.drafts.items():
                box.submit(kind, draft if isinstance(draft, str) else json.dumps(draft))
            box.close()
            try:
                options["collect"](data, snapshot, output, box)
                return StageResult()
            except ArtifactError:
                return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID)
            finally:
                options["on_outputs"](data, (("d" * 64, 12), ("d" * 64, 12)))

        return StubAdapter(run)

    def run(self, item=None):
        item = item or self.item
        return self.adapter.run(item["data"], item["output"], lambda: False)


def test_implement_patch_applies_and_handoff_uses_worker_files(engine, case, tmp_path):
    item = case()
    lab = Harness(engine, item, tmp_path)
    assert lab.adapter.executor(item["data"]) == "real"
    assert lab.run().error_kind is None
    handoff = parse_artifact("handoff", (item["output"] / file_name("handoff")).read_bytes())
    assert isinstance(handoff, Handoff)
    assert handoff.changed_files == ("src/planner.ts",)
    assert handoff.task_key == item["data"].task_key
    patch = (item["output"] / "diff").read_bytes()
    env = os.environ | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "apply", "--check", "-"],
        cwd=item["root"],
        env=env,
        input=patch,
        check=True,
        timeout=10,
        capture_output=True,
    )
    assert lab.options[0]["model"] == lab.settings.claude_model_strong
    assert lab.options[0]["allow_write"] is True
    assert all(not base.parent.exists() for base in lab.bases)


@pytest.mark.parametrize("change", ["edit", "delete", "rename", "mode"])
def test_refactor_rejects_changes_to_test_files_in_base(tmp_path, change):
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init")
    old = run_git(repo, "hash-object", "-w", "--stdin", input=b"old\n").decode().strip()
    new = run_git(repo, "hash-object", "-w", "--stdin", input=b"new\n").decode().strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{old},tests/old_test.py")
    base = run_git(repo, "write-tree").decode().strip()
    run_git(repo, "read-tree", base)
    if change == "edit":
        run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{new},tests/old_test.py")
    elif change == "delete":
        run_git(repo, "update-index", "--remove", "tests/old_test.py")
    elif change == "rename":
        run_git(repo, "update-index", "--remove", "tests/old_test.py")
        run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{old},tests/moved_test.py")
    else:
        run_git(repo, "update-index", "--add", "--cacheinfo", f"100755,{old},tests/old_test.py")
    after = run_git(repo, "write-tree").decode().strip()
    assert refactor_patch_problem(repo, base, diff_trees(repo, base, after))


def test_refactor_allows_new_test_and_later_task_edit(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init")
    old = run_git(repo, "hash-object", "-w", "--stdin", input=b"old\n").decode().strip()
    added = run_git(repo, "hash-object", "-w", "--stdin", input=b"added\n").decode().strip()
    changed = run_git(repo, "hash-object", "-w", "--stdin", input=b"changed\n").decode().strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{old},tests/old_test.py")
    base = run_git(repo, "write-tree").decode().strip()
    run_git(repo, "read-tree", base)
    run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{added},tests/new_test.py")
    first = run_git(repo, "write-tree").decode().strip()
    run_git(repo, "read-tree", first)
    run_git(repo, "update-index", "--add", "--cacheinfo", f"100644,{changed},tests/new_test.py")
    after = run_git(repo, "write-tree").decode().strip()
    # Patch của task sau chỉ khớp với cây đã có task trước.
    assert not refactor_patch_problem(repo, base, diff_trees(repo, first, after), start_sha=first)
    assert not refactor_patch_problem(repo, base, diff_trees(repo, base, first))


def test_small_change_plan_uses_completed_acceptance_digests(engine, case, tmp_path):
    item = case("plan")
    item["data"] = item["data"].model_copy(
        update={"workflow": "small-change", "task_key": None, "artifacts": {}}
    )
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={"plan": PLAN, "plan_md": "Plan", "acceptance": ACCEPTANCE, "requirements": "New"},
    )
    assert lab.run().error_kind is None
    acceptance = parse_artifact("acceptance", (item["output"] / file_name("acceptance")).read_bytes())
    plan = parse_artifact("plan", (item["output"] / file_name("plan")).read_bytes())
    assert isinstance(plan, Plan) and isinstance(acceptance, Acceptance)
    assert (
        plan.acceptance_digest
        == hashlib.sha256(canonical_json(acceptance.model_dump(mode="json"))).hexdigest()
    )
    assert plan.tasks[0].criteria == ("AC-NEW",)
    assert plan.base_sha == item["data"].base_sha and plan.config_digest == item["config"].digest
    assert (
        plan.digest
        == hashlib.sha256(canonical_json(plan.model_dump(mode="json", exclude={"digest"}))).hexdigest()
    )
    assert lab.options[0]["allow_write"] is False


@pytest.mark.parametrize("scope", ("delta", "full"))
def test_system_design_draft_runs_through_routed_submit_and_collect(engine, case, tmp_path, scope):
    item = case("system_design")
    item["data"] = item["data"].model_copy(
        update={
            "workflow": "feature",
            "task_key": None,
            "design_choice": "auto",
            "design_scope": scope,
            "cli": "claude",
        }
    )
    design = {
        "stack": [],
        "components": [
            {"id": "request-boundary", "name": "Request boundary", "responsibility": "Validate requests."}
        ],
        "connections": [],
        "data": [],
        "api": [],
        "layout": [],
        "decisions": (
            [
                {
                    "id": "request-path",
                    "choice": "Keep the API boundary",
                    "alternatives": "Inline the handler",
                    "reason": "Preserve a clear request boundary.",
                }
            ]
            if scope == "full"
            else []
        ),
        "assumptions": [],
        "change_reason": "Keep the current repository stack.",
    }
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"system_design": design})

    result = lab.run()

    assert result.error_kind is None
    completed = parse_artifact("system_design", (item["output"] / file_name("system_design")).read_bytes())
    assert isinstance(completed, SystemDesign)
    assert completed.scope == scope
    assert completed.designer == "claude"
    assert "required system design scope is " + scope in lab.options[0]["prompt"](item["data"])


def test_routed_plan_submit_returns_missing_design_link_and_accepts_repair(engine, case, tmp_path):
    item = case("plan")
    design = SystemDesign(
        stack=(),
        components=(),
        connections=(),
        data=(),
        api=(),
        layout=(),
        decisions=(
            DesignDecision(
                id="request-path",
                choice="Keep the API boundary",
                alternatives="Inline the handler",
                reason="Preserve a clear request boundary.",
            ),
        ),
        assumptions=(),
        scope="delta",
        designer="claude",
    )
    content = canonical_json(design.model_dump(mode="json"))
    artifacts = dict(item["data"].artifacts)
    artifacts["system_design"] = StageArtifact(
        id="design-1", sha256=hashlib.sha256(content).hexdigest(), content=content
    )
    item["data"] = item["data"].model_copy(
        update={
            "workflow": "feature",
            "task_key": None,
            "design_choice": "auto",
            "design_scope": "delta",
            "cli": "claude",
            "artifacts": artifacts,
        }
    )
    task = dict(PLAN["tasks"][0], criteria=[], design_refs=[])
    draft = dict(PLAN, tasks=[task])
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={"plan": draft, "plan_md": "Plan"},
    )

    with pytest.raises(OutputRejected) as rejected:
        lab.run()
    assert [(problem.code, problem.path) for problem in rejected.value.problems] == [
        ("plan_design_coverage", "request-path")
    ]

    repaired = dict(PLAN, tasks=[dict(task, design_refs=["request-path"])])
    lab.drafts = {"plan": repaired, "plan_md": "Plan"}
    assert lab.run().error_kind is None
    completed = parse_artifact("plan", (item["output"] / file_name("plan")).read_bytes())
    assert isinstance(completed, Plan)
    assert completed.design_digest == digest_of(design)
    assert completed.tasks[0].design_refs == ("request-path",)


@pytest.mark.parametrize("capture_error", [None, ErrorKind.ENVIRONMENT_MISSING])
def test_refactor_ui_plan_runs_base_capture_after_plan_output(
    engine, case, tmp_path, monkeypatch, capture_error
):
    from aegisflow.execution import routed_adapter

    item = case("plan")
    item["data"] = item["data"].model_copy(update={"workflow": "refactor", "touches_ui": True})
    draft_plan = {
        "tasks": [
            {
                **PLAN["tasks"][0],
                "touches_ui": True,
                "criteria": [],
                "ui": {"routes": ["/"], "states": ["success"], "new_components": [], "preview_files": []},
            }
        ],
        "required_suites": [],
    }
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={"plan": draft_plan, "plan_md": "Plan"},
    )
    seen = []

    def capture(*args, **kwargs):
        seen.append((kwargs["stage_input"].workflow, (kwargs["output_dir"] / "plan.json").is_file()))
        return capture_error

    from aegisflow.contracts.usage import UsageRecord

    receipt = UsageRecord(provider="fake", source_namespace="fake", provider_call_id="call", input_total=3)
    original_build = lab.adapter.build

    def build_with_receipt(**kwargs):
        adapter = original_build(**kwargs)
        return StubAdapter(lambda *args: adapter.run(*args).model_copy(update={"receipts": (receipt,)}))

    lab.adapter.build = build_with_receipt
    cast(Any, lab.adapter).system_stages = SimpleNamespace(
        root=product_root(tmp_path), docker=SimpleNamespace(install_id="fake"), handles=lambda _outputs: False
    )
    monkeypatch.setattr(routed_adapter, "run_base_capture_stage", capture)
    result = lab.run()
    assert result.error_kind == capture_error
    assert result.model_called and result.receipts == (receipt,)
    assert seen == [("refactor", True)]


def test_outside_file_remembers_scope_violation(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path)
    original = lab.diff

    def diff(snapshot, base, allowed_files):
        (lab.copies[snapshot.volume] / "outside.txt").write_text("outside")
        return original(snapshot, base, allowed_files)

    lab.adapter.diff = diff
    result = lab.run()
    assert result.error_kind == ErrorKind.SCOPE_VIOLATION
    assert result.cause is not None
    assert result.cause.code == "scope_violation"
    assert result.cause.items == ("outside.txt",)
    assert not tuple(lab.item["output"].iterdir())


@pytest.mark.parametrize(
    "ui,edited,allowed",
    [
        (True, "src/planner.ts", True),
        (True, "preview/page.tsx", True),
        (True, "docs/needed.md", True),
        (True, "docs/unrelated.md", False),
        (True, "README.md", False),
        (False, "src/planner.ts", False),
    ],
)
def test_prototype_may_change_ui_task_and_preview_files_only(engine, case, tmp_path, ui, edited, allowed):
    item = case("prototype")
    plan = json.loads(item["data"].artifacts["plan"].content)
    task = plan["tasks"][-1] | {"key": "TASK-1", "depends_on": [], "touches_ui": ui, "ui": None}
    if ui:
        task["ui"] = {"routes": ["/"], "states": ["success"], "new_components": [], "preview_files": []}
    other = task | {"ui": None, "touches_ui": False}
    plan["tasks"] = [
        other | {"key": "TASK-2", "allowed_files": ["docs/needed.md"]},
        other | {"key": "TASK-3", "allowed_files": ["docs/unrelated.md"]},
        task | {"depends_on": ["TASK-2"]},
    ]
    content = canonical_json(plan)
    item["data"] = item["data"].model_copy(
        update={
            "task_key": None,
            "artifacts": dict(item["data"].artifacts)
            | {"plan": StageArtifact(id="plan", sha256=hashlib.sha256(content).hexdigest(), content=content)},
        }
    )
    root = tmp_path / "product"
    (root / "config/ui").mkdir(parents=True)
    with engine.connect() as conn:
        binding = conn.scalar(
            select(t.repository_binding.c.id).where(t.repository_binding.c.project_id == item["project"])
        )
    (root / f"config/ui/{binding}.yaml").write_text(UI_CONFIG)
    draft = {
        "mode": "route",
        "preview_urls": ["/"],
        "states": ["success"],
        "components": {"reused": [], "created": []},
        "preview_only_files": [],
        "changes": [{"path": edited, "task_key": "TASK-1"}],
    }
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"prototype": draft})
    lab.adapter.system_stages = cast(Any, SimpleNamespace(root=root, handles=lambda _: False))
    seen = []

    def diff(snapshot, base, allowed_files):
        path = lab.copies[snapshot.volume] / edited
        path.parent.mkdir(exist_ok=True)
        path.write_text("changed\n")
        seen.append(compute_diff(base, lab.copies[snapshot.volume], allowed_files=allowed_files))
        return seen[-1]

    lab.adapter.diff = diff
    result = lab.run()
    assert seen and seen[0].outside == (() if allowed else (edited,))
    assert ("- docs/needed.md" in lab.options[0]["prompt"](item["data"])) is ui
    assert result.error_kind == (None if allowed else ErrorKind.SCOPE_VIOLATION)


def test_planner_is_told_the_names_and_a_test_path_is_not_a_suite(engine, case, tmp_path):
    item = case("plan")
    item["data"] = item["data"].model_copy(update={"task_key": None, "artifacts": {}})
    root = product_root(tmp_path)
    with engine.connect() as conn:
        binding = conn.scalar(
            select(t.repository_binding.c.id).where(t.repository_binding.c.project_id == item["project"])
        )
    (root / f"config/ui/{binding}.yaml").write_text(UI_CONFIG)
    draft = {**PLAN, "required_suites": ["src/planner.test.ts"]}
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"plan": draft})
    lab.adapter.system_stages = cast(Any, SimpleNamespace(root=root, handles=lambda _: False))
    with pytest.raises(OutputRejected) as caught:
        lab.run()
    assert [(p.path, p.code) for p in caught.value.problems] == [("required_suites[0]", "suite_unknown")]
    text = lab.options[0]["prompt"](item["data"])
    assert "pytest, node-test, vitest" in text and "ui.states" in text


@pytest.mark.parametrize("mode", ["empty", "rejected", "diff-rejected"])
def test_invalid_or_unchanged_output_writes_no_file(engine, case, tmp_path, mode):
    from aegisflow.runtime.diff import DiffRejected

    item = case("plan" if mode == "rejected" else "handoff")
    if mode == "rejected":
        item["data"] = item["data"].model_copy(
            update={"workflow": "small-change", "task_key": None, "artifacts": {}}
        )
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=mode != "empty",
        drafts=(
            {
                "acceptance": ACCEPTANCE,
                "plan": {**PLAN, "tasks": [{**PLAN["tasks"][0], "criteria": []}]},
                "plan_md": "Plan",
                "requirements": "New",
            }
            if mode == "rejected"
            else None
        ),
    )
    if mode == "diff-rejected":

        def rejected(*args):
            raise DiffRejected("symlink")

        lab.adapter.diff = rejected
    result = lab.run()
    assert result.error_kind == (ErrorKind.NO_CHANGE if mode == "empty" else ErrorKind.ARTIFACT_INVALID)
    assert result.cause is not None
    assert result.cause.code == ("no_change" if mode == "empty" else "artifact_invalid")
    assert len(lab.options) == 1
    assert not tuple(item["output"].iterdir())


def test_blocked_rules_do_not_build(engine, case, tmp_path):
    item = case(
        files={
            "AGENTS.md": "@src/shared.md\n```aegisflow\nmode: root\n```\n",
            "src/shared.md": "```aegisflow\nmode: imported\n```\n",
        }
    )
    lab = Harness(engine, item, tmp_path)
    result = lab.run()
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID and result.model_called is False
    assert lab.options == []


@pytest.mark.parametrize("mode", ["simulated", "no-clone", "non-llm"])
def test_fake_routes(engine, db, case, tmp_path, mode):
    item = case("handoff" if mode != "non-llm" else "verify")
    lab = Harness(engine, item, tmp_path)
    if mode == "simulated":
        lab.adapter.settings = lab.settings.model_copy(update={"execution": "simulated"})
    elif mode == "no-clone":
        db.execute(update(t.repository_binding).values(clone_path=None))
        db.commit()
    assert lab.adapter.executor(item["data"]) == "simulated"
    assert lab.run().model_called is False
    assert lab.fake_calls == [item["data"].attempt_id] and lab.options == []


def test_every_route_dispatches_only_to_its_runner(engine, db, case, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from aegisflow.execution import routed_adapter

    item = case()
    lab = Harness(engine, item, tmp_path)
    registry = item["registry"]
    deterministic = {
        output: next(
            stage_id
            for stage_id, stage in registry.stages.items()
            if stage.kind == "deterministic" and output in adapter_outputs(stage, "feature")
        )
        for output in ("plan", "verify", "design_check", "context_pack")
    }
    calls: list[str] = []

    def system(name, result=None):
        def runner(*args, **kwargs):
            calls.append(name)
            return result or StageResult()

        return runner

    system_stages = SimpleNamespace(
        handles=lambda outputs: outputs == frozenset({"verify"}),
        generate=system("generate"),
        run=system("system"),
    )
    lab.adapter.system_stages = cast(Any, system_stages)
    lab.adapter.fake = StubAdapter(lambda data, output, stop: calls.append("fake") or StageResult())
    lab.adapter.build = lambda **options: StubAdapter(
        lambda data, output, stop: calls.append("cli") or StageResult()
    )

    def context(*args, **kwargs):
        calls.append("context")

    monkeypatch.setattr(routed_adapter, "write_context_pack", context)

    def data(stage_id):
        return item["data"].model_copy(update={"stage_id": stage_id})

    cases = [
        ("settings_simulated", data(item["data"].stage_id), "simulated", "fake"),
        ("generated_clone", data(deterministic["plan"]), "machine", "generate"),
        ("missing_machine", data(deterministic["design_check"]), "machine", None),
        ("context", data(deterministic["context_pack"]), "machine", "context"),
        ("system", data(deterministic["verify"]), "machine", "system"),
        ("real", item["data"], "real", "cli"),
    ]
    for name, stage_input, expected_executor, expected_call in cases:
        calls.clear()
        lab.adapter.settings = lab.settings.model_copy(
            update={"execution": "simulated" if name == "settings_simulated" else "claude"}
        )
        if name == "missing_machine":
            lab.adapter.system_stages = cast(Any, system_stages)
            system_stages.handles = lambda outputs: False
            db.execute(update(t.repository_binding).values(clone_path=None))
            db.commit()
        else:
            system_stages.handles = lambda outputs: outputs == frozenset({"verify"})
            db.execute(update(t.repository_binding).values(clone_path=str(item["root"])))
            db.commit()
        assert lab.adapter.executor(stage_input) == expected_executor, name
        result = lab.adapter.run(stage_input, item["output"], lambda: False)
        assert calls == ([expected_call] if expected_call else [])
        if name == "missing_machine":
            assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING

    no_clone = data(item["data"].stage_id)
    db.execute(update(t.repository_binding).values(clone_path=None))
    db.commit()
    calls.clear()
    assert lab.adapter.executor(no_clone) == "simulated"
    lab.adapter.run(no_clone, item["output"], lambda: False)
    assert calls == ["fake"]

    first = data(item["data"].stage_id)
    second = data(deterministic["context_pack"]).model_copy(update={"attempt_id": uuid4().hex})
    lab.adapter.settings = lab.settings.model_copy(update={"execution": "claude"})
    db.execute(update(t.repository_binding).values(clone_path=str(item["root"])))
    db.commit()
    calls.clear()
    assert lab.adapter.executor(first) == "real"
    lab.adapter.run(second, item["output"], lambda: False)
    assert calls == ["context"]

    calls.clear()
    lab.adapter.run(data(item["data"].stage_id), item["output"], lambda: False)
    assert calls == ["cli"]


def test_context_pack_comes_from_git(engine, case, tmp_path):
    item = case("context_pack")
    lab = Harness(engine, item, tmp_path)
    assert lab.adapter.executor(item["data"]) == "machine"
    assert lab.run().model_called is False
    pack = parse_artifact("context_pack", (item["output"] / file_name("context_pack")).read_bytes())
    assert isinstance(pack, ContextPack)
    assert pack.base_sha == item["data"].base_sha and pack.config_digest == item["config"].digest
    assert lab.fake_calls == [] and lab.options == []


def test_repository_skill_directory_equals_git_blobs(engine, case, tmp_path):
    # Repo thay thế skill đúng chức năng đã khai, không tự thêm quyền.
    from aegisflow.context.config import Condition

    registry, config = _config_and_registry()
    stage = stage_for("handoff")
    skill = config.skills[0].model_copy(update={"stages": (stage,), "when": {stage: Condition()}})
    files = {
        f".claude/skills/{skill.function}/SKILL.md": "---\ndescription: Local skill\n---\nRead guide\n",
        f".claude/skills/{skill.function}/guide.md": "Pinned guide\n",
    }
    item = case(files=files)
    root = item["root"] / ".claude/skills" / skill.function
    expected = skill_digest(root)
    (root / "guide.md").write_text("Changed working copy\n")
    item["config"] = config.model_copy(update={"skills": (skill,)})
    lab = Harness(engine, item, tmp_path)
    build = lab.build
    observed = []

    def inspect(**kwargs):
        directory, digest = kwargs["skills"][skill.function]
        observed.append(directory)
        assert directory.name == skill.function and directory.parent.name == "skills"
        assert digest == expected == skill_digest(directory)
        assert {
            path.relative_to(directory).as_posix(): path.read_text()
            for path in directory.rglob("*")
            if path.is_file()
        } == {name.split(f"{skill.function}/", 1)[1]: text for name, text in files.items()}
        return build(**kwargs)

    lab.adapter.build = inspect
    assert registry.stages[stage].kind == "llm"
    assert lab.run().error_kind is None
    assert len(observed) == 1 and not observed[0].exists()


def test_build_failure_cleans_directory_and_passes_error(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path)
    seen = []

    def broken(**kwargs):
        seen.extend(path for path, _ in kwargs["skills"].values())
        grant = Grant(
            install_id="fake",
            attempt_id=lab.item["data"].attempt_id,
            request_id=lab.item["data"].request_id,
            generation=1,
            policy_epoch=0,
            writable=True,
        )
        kwargs["workspace"](lab.item["data"], grant)
        raise LookupError("build_failed")

    lab.adapter.build = broken
    with pytest.raises(LookupError, match="build_failed"):
        lab.run()
    assert lab.bases and all(not base.parent.exists() for base in lab.bases)
    assert all(not path.exists() for path in seen)


def test_tool_output_rows_are_recorded_once(engine, db, case, tmp_path):
    lab = Harness(engine, case(), tmp_path)
    assert lab.run().error_kind is None
    rows = db.execute(select(t.tool_output)).all()
    assert [(row.project_id, row.attempt_id, row.sha256, row.size_bytes) for row in rows] == [
        (lab.item["project"], lab.item["data"].attempt_id, "d" * 64, 12)
    ]


def test_two_threads_keep_run_context_separate(engine, case, tmp_path):
    one, two = case(), case()
    lab = Harness(engine, one, tmp_path, barrier=Barrier(2))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lab.run, (one, two)))
    assert all(result.error_kind is None for result in results)
    for item in (one, two):
        patch = (item["output"] / "diff").read_bytes()
        other = two if item is one else one
        assert item["data"].attempt_id.encode() in patch
        assert other["data"].attempt_id.encode() not in patch
    assert len({base.parent for base in lab.bases}) == 2
    assert all(not base.parent.exists() for base in lab.bases)


def test_configured_skill_directory_and_cheap_read_only_stage(engine, case, tmp_path):
    from aegisflow.context.config import Condition

    item = case("acceptance")
    stage = item["data"].stage_id
    skill = item["config"].skills[0].model_copy(update={"stages": (stage,), "when": {stage: Condition()}})
    root = tmp_path / "configured"
    directory = root / skill.source.path
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("Configured skill\n")
    skill = skill.model_copy(update={"sha256": skill_digest(directory)})
    item["config"] = item["config"].model_copy(update={"skills": (skill,)})
    item["data"] = item["data"].model_copy(update={"artifacts": {}, "task_key": None})
    lab = Harness(
        engine, item, tmp_path, edit=False, drafts={"acceptance": ACCEPTANCE, "requirements": "Requirements"}
    )
    lab.adapter.settings = lab.settings.model_copy(update={"skill_roots": f"{skill.source.root}={root}"})

    def unexpected_diff(*args):
        pytest.fail("read_only_stage_computed_diff")

    lab.adapter.diff = unexpected_diff
    assert lab.run().error_kind is None
    assert lab.options[0]["skills"] == {skill.id: (directory, skill.sha256)}
    assert lab.options[0]["model"] == lab.settings.claude_model_cheap
    assert lab.options[0]["allow_write"] is False
    assert directory.is_dir()


def test_lost_lease_passes_without_build(engine, db, case, tmp_path):
    from aegisflow.orchestration.commit import LeaseLost

    item = case()
    db.execute(
        update(t.attempt)
        .where(t.attempt.c.id == item["data"].attempt_id)
        .values(generation=item["data"].generation + 1)
    )
    db.commit()
    lab = Harness(engine, item, tmp_path)
    with pytest.raises(LeaseLost):
        lab.run()
    assert lab.options == []


@pytest.mark.parametrize("defaults", ["both", "diff"])
def test_default_workspace_diff_use_grant_install(engine, case, tmp_path, monkeypatch, defaults):
    from aegisflow.execution import routed_adapter as module

    lab = Harness(engine, case(), tmp_path)
    seen = []

    def prepare(docker, grant, tree, base, *, work=None):
        seen.append(("workspace", docker.install_id))
        return lab.workspace(grant, tree, base, work=work), None

    def collect(docker, snapshot, base, *, allowed_files):
        seen.append(("diff", docker.install_id))
        return lab.diff(snapshot, base, allowed_files)

    monkeypatch.setattr(module, "prepare_workspace", prepare)
    monkeypatch.setattr(module, "collect_diff", collect)
    lab.adapter.diff = None
    if defaults == "both":
        lab.adapter.workspace = None
    assert lab.run().error_kind is None
    assert seen == ([("workspace", "fake")] if defaults == "both" else []) + [("diff", "fake")]


@pytest.mark.parametrize("error", ["delivery", "git", "artifact"])
def test_rejected_task_source_never_builds_or_calls_model(engine, case, tmp_path, monkeypatch, error):
    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.delivery.git import GitFailed
    from aegisflow.execution import routed_adapter

    lab = Harness(engine, case(), tmp_path)
    calls = []

    def reject(*args, **kwargs):
        calls.append(1)
        if error == "delivery":
            raise DeliveryRejected("dependency_invalid")
        if error == "git":
            raise GitFailed("patch_conflict")
        raise ArtifactError("artifact_corrupt")

    monkeypatch.setattr(routed_adapter, "load_task_source", reject)
    if error == "artifact":
        with pytest.raises(ArtifactError):
            lab.run()
    else:
        result = lab.run()
        assert result.error_kind == ErrorKind.ARTIFACT_INVALID and not result.model_called
    assert calls == [1]
    assert lab.options == []
    assert lab.fake_calls == []


def test_task_workspace_keeps_seed_and_excludes_dependency_diff(engine, case, tmp_path, monkeypatch):
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.task_source import TaskSource

    item = case()
    root = item["root"]
    env = os.environ | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def commit():
        for args in (("add", "-A"), ("commit", "-qm", "checkpoint")):
            subprocess.run(
                ("git", "-c", "core.hooksPath=/dev/null", *args),
                cwd=root,
                env=env,
                timeout=10,
                check=True,
                capture_output=True,
            )
        return subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", "rev-parse", "HEAD"),
            cwd=root,
            env=env,
            timeout=10,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    (root / "src/dependency.ts").write_text("export const dependency = 1;\n")
    start = commit()
    (root / "src/planner.ts").write_text("export const repaired = 1;\n")
    work = commit()
    source = TaskSource(
        start_sha=start, work_sha=work, seed=b"earlier patch", handoffs={}, seed_dropped=False
    )
    monkeypatch.setattr(routed_adapter, "load_task_source", lambda *args, **kwargs: source)
    lab = Harness(engine, item, tmp_path, edit=False)
    original_workspace = lab.workspace
    seen = []

    def inspect_workspace(grant, tree, base, *, work=None):
        snapshot = original_workspace(grant, tree, base, work=work)
        seen.append((lab.copies[grant.attempt_id] / "src/dependency.ts").read_text())
        return snapshot

    lab.adapter.workspace = inspect_workspace
    result = lab.run()
    assert result.error_kind is None
    from sqlalchemy import select

    with engine.connect() as conn:
        assert conn.scalar(select(t.code_graph.c.commit_sha)) == start
    patch = (item["output"] / file_name("diff")).read_bytes()
    assert b"repaired" in patch
    assert b"dependency.ts" not in patch
    assert seen == ["export const dependency = 1;\n"]


def test_review_rejected_candidate_never_calls_model(engine, case, tmp_path, monkeypatch):
    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.execution import routed_adapter

    item = case("review")
    item["data"] = item["data"].model_copy(update={"task_key": None})
    called = []

    def reject(*args, **kwargs):
        called.append(True)
        raise DeliveryRejected("stale_candidate")

    monkeypatch.setattr(routed_adapter, "load_review_source", reject, raising=False)
    lab = Harness(engine, item, tmp_path, edit=False, drafts={})
    result = lab.run()
    assert called == [True]
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert not result.model_called
    assert not lab.options


@pytest.mark.parametrize("kind", ["verify", "security", "pr", "screenshots"])
def test_system_stage_routes_only_with_clone(engine, case, tmp_path, monkeypatch, kind):
    from aegisflow.execution import routed_adapter

    item = case(output=kind)
    lab = Harness(engine, item, tmp_path)
    calls = []

    class System:
        def handles(self, outputs):
            expected = (
                frozenset({"design_check", "screenshots"}) if kind == "screenshots" else frozenset({kind})
            )
            return outputs == expected

        def run(self, data, output, stop, *, clone, outputs):
            calls.append((clone, outputs))
            return StageResult(model_called=False)

    monkeypatch.setattr(lab.adapter, "system_stages", System())
    assert lab.adapter.executor(item["data"]) == "machine"
    lab.run()
    expected = frozenset({"design_check", "screenshots"}) if kind == "screenshots" else frozenset({kind})
    assert len(calls) == 1 and calls[0][1] == expected
    monkeypatch.setattr(routed_adapter, "find_clone", lambda *args: None)
    result = lab.run()
    assert len(calls) == 1
    if kind == "screenshots":
        assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
        assert not lab.fake_calls
    else:
        assert len(lab.fake_calls) == 1


def test_simulated_github_uses_fake_for_pr(engine, case, tmp_path):
    from aegisflow.execution.system_stages import SystemStages

    item = case(output="pr")
    lab = Harness(engine, item, tmp_path)
    lab.adapter.system_stages = SystemStages(
        engine, BlobStore(tmp_path), lab.settings, root=tmp_path, docker=None
    )
    result = lab.run()
    assert not result.model_called and len(lab.fake_calls) == 1


@pytest.mark.parametrize(
    "setting,code", [("off", None), ("off", "dependencies_disabled"), ("on", "dependencies_failed")]
)
def test_bugfix_dependent_repro_starts_from_base(engine, case, tmp_path, monkeypatch, setting, code):
    from pathlib import Path
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.execution import routed_adapter, stage_runtime, system_stages, task_source
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.system_stages import SystemStages

    item = case()
    stage = next(
        key for key, value in item["registry"].stages.items() if "repro" in adapter_outputs(value, "bugfix")
    )
    artifacts = dict(item["data"].artifacts)
    plan = Plan.model_validate_json(artifacts["plan"].content)
    assert plan.tasks[-1].depends_on
    plan = plan.model_copy(update={"workflow": "bugfix"})
    content = canonical_json(plan.model_dump(mode="json"))
    artifacts["plan"] = StageArtifact(id="plan", sha256=hashlib.sha256(content).hexdigest(), content=content)
    item["data"] = item["data"].model_copy(
        update={"stage_id": stage, "workflow": "bugfix", "artifacts": artifacts}
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == item["data"].run_id).values(stage_id=stage)
        )
    snapshot = (plan, {}, [], None)
    monkeypatch.setattr(task_source, "_snapshot", lambda *args: snapshot)
    monkeypatch.setattr(routed_adapter, "_snapshot", lambda *args: snapshot)
    monkeypatch.setattr(routed_adapter, "load_task_source", task_source.load_task_source)
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={
            "repro": {
                "test_id": "case",
                "file": "src/new.test.ts",
                "command": "node-test",
                "exit_code": 1,
                "failure_signature": "claim",
                "output_tail": "claim",
                "failed_before_fix": True,
            }
        },
    )
    old_build = lab.build
    base_contents = []

    def build(**options):
        original_workspace = options["workspace"]

        def workspace(data, grant):
            snap = original_workspace(data, grant)
            base_contents.append((lab.copies[grant.attempt_id] / "src/planner.ts").read_text())
            (lab.copies[grant.attempt_id] / "src/new.test.ts").write_text("test content\n")
            return snap

        options["workspace"] = workspace
        return old_build(**options)

    lab.adapter.build = build
    lab.adapter.system_stages = cast(
        SystemStages, SimpleNamespace(handles=lambda outputs: False, root=Path(__file__).resolve().parents[3])
    )
    lab.adapter.settings = lab.settings.model_copy(update={"dependencies": setting})
    installs = []
    monkeypatch.setattr(
        system_stages,
        "dependencies_installer",
        lambda settings, owner: stage_runtime.dependencies_installer(
            settings, owner, lambda *a, **kw: installs.append(kw)
        ),
    )
    seen = []

    def repro(**kwargs):
        seen.append(kwargs["stage_input"].base_sha)
        kwargs["install"](None, object(), deadline_s=5)
        assert kwargs["packages_on"] is (setting == "on")
        if code:
            kwargs["on_blocked"](code)
            return ErrorKind.ENVIRONMENT_MISSING
        return ErrorKind.TEST_FAIL

    lab.adapter.repro = repro
    result = lab.run()
    assert result.error_kind == (ErrorKind.ENVIRONMENT_MISSING if code else ErrorKind.TEST_FAIL)
    assert result.block_reason == code
    assert installs[0]["enabled"] is (setting == "on")
    assert installs[0]["request_id"] == item["data"].attempt_id
    assert result.model_called
    assert seen == [item["data"].base_sha]
    assert base_contents == ["export const plan = 1;\n"]


@pytest.mark.parametrize("locked", ["edited", "untouched", "absent"])
def test_implement_refuses_changes_to_locked_repro(engine, case, tmp_path, locked):
    from aegisflow.contracts.artifacts import Repro
    from aegisflow.execution.adapter import StageArtifact

    files = {"src/test_bug.ts": "locked\n"} if locked != "absent" else {}
    item = case(files=files)
    file = "src/planner.ts" if locked == "edited" else "src/test_bug.ts"
    content = (item["root"] / file).read_bytes() if (item["root"] / file).is_file() else b"locked\n"
    repro = Repro(
        test_id="case",
        file=file,
        test_sha256=hashlib.sha256(content).hexdigest(),
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    payload = repro.model_dump_json().encode()
    artifact = StageArtifact(id="repro", sha256=hashlib.sha256(payload).hexdigest(), content=payload)
    item["data"] = item["data"].model_copy(
        update={"artifacts": {**item["data"].artifacts, "repro": artifact}}
    )
    result = Harness(engine, item, tmp_path).run()
    assert result.error_kind == (None if locked == "untouched" else ErrorKind.SCOPE_VIOLATION)
    if locked != "untouched":
        assert result.cause is not None
        assert result.cause.code == "repro_changed"


@pytest.mark.parametrize("workflow", ["refactor", "feature"])
def test_only_refactor_locks_the_old_tests(engine, case, tmp_path, monkeypatch, workflow):
    monkeypatch.setattr("aegisflow.quality.repro.is_test_path", lambda path: path == "src/planner.ts")
    item = case()
    item["data"] = item["data"].model_copy(update={"workflow": workflow})
    result = Harness(engine, item, tmp_path).run()
    assert result.error_kind == (ErrorKind.SCOPE_VIOLATION if workflow == "refactor" else None)


def test_stage_cli_selects_codex_builder_model_and_manifest(engine, case, tmp_path):
    item = case("acceptance")
    item["data"] = item["data"].model_copy(update={"artifacts": {}, "task_key": None, "cli": "codex"})
    lab = Harness(
        engine, item, tmp_path, edit=False, drafts={"acceptance": ACCEPTANCE, "requirements": "Requirements"}
    )
    lab.adapter.settings = lab.settings.model_copy(
        update={
            "codex_path": tmp_path / "codex",
            "codex_account": "openai-account",
            "codex_model_cheap": "gpt-mini",
            "codex_model_strong": "gpt-pro",
        }
    )
    lab.adapter.builds = {"codex": lab.build}
    lab.adapter.certified = CERTIFIED | frozenset({("codex", "read"), ("codex", "edit")})
    result = lab.run()
    assert result.error_kind is None
    assert lab.options[0]["model"] == "gpt-mini"
    prompt = lab.options[0]["prompt"](item["data"])
    assert "codex" in prompt


@pytest.mark.parametrize(("workflow", "touches_ui"), [("refactor", False), ("feature", True)])
def test_non_capture_plans_keep_identical_bytes(engine, case, tmp_path, monkeypatch, workflow, touches_ui):
    from aegisflow.execution import routed_adapter

    item = case("plan")
    item["data"] = item["data"].model_copy(update={"workflow": workflow, "touches_ui": touches_ui})
    draft = {"tasks": [{**PLAN["tasks"][0], "criteria": []}], "required_suites": []}
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"plan": draft, "plan_md": "Plan"})
    cast(Any, lab.adapter).system_stages = SimpleNamespace(
        root=product_root(tmp_path), docker=SimpleNamespace(install_id="fake"), handles=lambda _outputs: False
    )
    assert lab.run().error_kind is None
    path = item["output"] / file_name("plan")
    before = path.read_bytes()
    monkeypatch.setattr(
        routed_adapter, "run_base_capture_stage", lambda *_args, **_kwargs: pytest.fail("capture called")
    )
    assert lab.run().error_kind is None
    assert path.read_bytes() == before


class InterruptedHarness(Harness):
    """CLI bị cắt giữa lượt: cây làm việc đã đổi nhưng không có output nào được nộp."""

    def __init__(self, engine, item, tmp_path, change, kind=ErrorKind.QUOTA):
        super().__init__(engine, item, tmp_path)
        self.change, self.kind = change, kind

    def build(self, **options):
        def run(data, output, stop):
            grant = Grant(
                install_id="fake",
                attempt_id=data.attempt_id,
                request_id=data.request_id,
                generation=data.generation,
                policy_epoch=data.policy_epoch,
                writable=True,
            )
            snapshot = options["workspace"](data, grant)
            self.change(self.copies[data.attempt_id])
            return StageResult(
                error_kind=self.kind, unfinished=options["unfinished"](data, snapshot, self.kind)
            )

        return StubAdapter(run)


def edit_planner(root, text="half done\n"):
    (root / "src/planner.ts").write_text(text)


def test_interrupted_run_returns_its_patch_without_outputs(engine, case, tmp_path):
    item = case()
    result = InterruptedHarness(engine, item, tmp_path, edit_planner).run()
    assert result.error_kind == ErrorKind.QUOTA
    assert result.unfinished is not None and b"+half done" in result.unfinished
    assert not tuple(item["output"].iterdir())


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("outside", "scope_violation"),
        ("symlink", "symlink"),
        ("secret", "secret_suspected"),
        ("unchanged", "no_change"),
        ("broken", "LookupError"),
    ],
)
def test_rejected_unfinished_work_leaves_only_a_code(engine, case, tmp_path, caplog, mode, code):
    secret = "ghp_" + "q" * 36

    def change(root):
        if mode == "outside":
            edit_planner(root)
            (root / "private-name.txt").write_text("outside")
        elif mode == "symlink":
            edit_planner(root)
            (root / "src/private-name.ts").symlink_to("/etc/passwd")
        elif mode == "secret":
            edit_planner(root, f"const key = '{secret}';\n")

    lab = InterruptedHarness(engine, case(), tmp_path, change)
    if mode == "broken":

        def broken(*_):
            raise LookupError("private-name")

        lab.adapter.diff = broken
    with caplog.at_level("INFO"):
        result = lab.run()
    # Lỗi của lượt vẫn là quota, không thành scope_violation: việc chuyển CLI không đổi.
    assert (result.error_kind, result.unfinished) == (ErrorKind.QUOTA, None)
    assert f"unfinished_diff dropped code={code}" in caplog.text
    assert "private-name" not in caplog.text and secret not in caplog.text
    assert not (tmp_path / "quarantine").exists() and not (tmp_path / "sha256").exists()


@pytest.mark.parametrize("late", [False, True])
def test_stopped_run_keeps_its_patch_only_when_time_ran_out(engine, case, tmp_path, monkeypatch, late):
    from aegisflow.execution import routed_adapter

    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(routed_adapter, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def change(root):
        edit_planner(root)
        clock.now = 10.0**6 if late else 1.0

    result = InterruptedHarness(engine, case(), tmp_path, change, ErrorKind.CRASH).run()
    assert (result.unfinished is not None) is late


def test_unfinished_repair_without_new_work_is_not_kept(engine, case, tmp_path, monkeypatch):
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.task_source import TaskSource

    def run(change, seed=None):
        item = case()
        base = item["data"].base_sha
        source = TaskSource(start_sha=base, work_sha=base, seed=seed, handoffs={}, seed_dropped=False)
        monkeypatch.setattr(routed_adapter, "load_task_source", lambda *a, **kw: source)
        return InterruptedHarness(engine, item, tmp_path, change).run().unfinished

    first = run(edit_planner)
    assert first is not None
    # Cây sau lượt chỉ có đúng phần việc đã nhận từ trước.
    assert run(edit_planner, first) is None
    assert run(lambda root: edit_planner(root, "new\n"), first) is not None


def test_pinned_route_wins_over_settings_and_stage_cli(engine, case, tmp_path):
    from aegisflow.execution.adapter import PinnedRoute

    item = case()
    harness = Harness(engine, item, tmp_path)
    item["data"] = item["data"].model_copy(
        update={
            "cli": "codex",
            "route": PinnedRoute(
                cli="claude",
                model="pinned-model",
                account_id="pinned-account",
                account_epoch=3,
                reason="available",
                rule_version="v1",
            ),
        }
    )
    harness.run()
    assert len(harness.options) == 1
    assert harness.options[0]["model"] == "pinned-model"
    assert harness.options[0]["account_id"] == "pinned-account"


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_builder_requires_pinned_account(cli, engine, tmp_path):
    from unittest.mock import MagicMock

    from aegisflow.execution.claude_build import _AuthAdapter, cli_builder
    from aegisflow.runtime.docker import Docker

    settings = Settings(
        database_url="postgresql://unused",
        data_dir=tmp_path,
        execution="claude",
        claude_account="legacy-claude",
        codex_account="legacy-codex",
    )
    build = cli_builder(cli, engine, settings, MagicMock(spec=Docker), binary=lambda: None)
    assert isinstance(build(skills={}), _AuthAdapter)


def test_scope_cause_caps_paths(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path)
    original = lab.diff

    def diff(snapshot, base, allowed_files):
        for i in range(25):
            (lab.copies[snapshot.volume] / f"outside-{i:02}.txt").write_text("x")
        return original(snapshot, base, allowed_files)

    lab.adapter.diff = diff
    result = lab.run()
    assert result.cause is not None
    assert result.cause.code == "scope_violation"
    assert len(result.cause.items) == 20
    assert result.cause.items == tuple(sorted(result.cause.items))


def test_missing_output_cause_names_output(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path, drafts={})
    result = lab.run()
    assert result.cause is not None
    assert result.cause.code == "output_missing"
    assert result.cause.items == ("handoff",)


def test_unchanged_repair_has_no_change_cause(engine, case, tmp_path, monkeypatch):
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.adapter import StageArtifact
    from aegisflow.execution.task_source import TaskSource

    item = case()
    base = item["data"].base_sha
    source = TaskSource(start_sha=base, work_sha=base, seed=b"patch", handoffs={}, seed_dropped=False)
    monkeypatch.setattr(routed_adapter, "load_task_source", lambda *args, **kwargs: source)
    monkeypatch.setattr(routed_adapter, "apply_patch", lambda *args: base)
    monkeypatch.setattr(routed_adapter, "tree_sha", lambda *args: "same")
    item["data"] = item["data"].model_copy(
        update={"feedback": {"verify": StageArtifact(id="verify", sha256="a" * 64, content=b"report")}}
    )
    result = Harness(engine, item, tmp_path).run()
    assert result.error_kind == ErrorKind.NO_CHANGE
    assert result.cause is not None
    assert result.cause.code == "no_change"


def test_open_task_without_changes_reports_no_change(engine, case, tmp_path):
    result = Harness(engine, case(), tmp_path, edit=False).run()
    assert result.error_kind == ErrorKind.NO_CHANGE


def test_only_ignored_files_reports_count(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path, edit=False)
    original = lab.diff

    def diff(snapshot, base, allowed_files):
        ignored = lab.copies[snapshot.volume] / ".next"
        ignored.mkdir()
        (ignored / "cache").write_text("generated")
        return original(snapshot, base, allowed_files)

    lab.adapter.diff = diff
    result = lab.run()
    assert result.error_kind == ErrorKind.NO_CHANGE
    assert result.cause is not None
    assert result.cause.items == ("omitted_files=1",)


def test_timeout_has_cause_but_quota_does_not(engine, case, tmp_path):
    timeout = InterruptedHarness(engine, case(), tmp_path, edit_planner, ErrorKind.TIMEOUT).run()
    assert timeout.cause is not None and timeout.cause.code == "timeout"
    quota = InterruptedHarness(engine, case(), tmp_path, edit_planner, ErrorKind.QUOTA).run()
    assert quota.cause is None


def test_long_secret_path_is_masked_before_truncation(engine, case, tmp_path):
    lab = Harness(engine, case(), tmp_path)
    original = lab.diff
    secret = "ghp_" + "q" * 36

    def diff(snapshot, base, allowed_files):
        (lab.copies[snapshot.volume] / ("a" * 180 + "." + secret)).write_text("x")
        return original(snapshot, base, allowed_files)

    lab.adapter.diff = diff
    result = lab.run()
    assert result.cause is not None
    count = len(result.cause.items)
    assert count == 1
    length = len(result.cause.items[0])
    assert length <= 200
    leaked = secret[:4] in result.cause.items[0]
    assert not leaked


def test_simulated_timeout_cause_only_for_model_stage(engine, case, tmp_path):
    for output, expected in (("handoff", "timeout"), ("verify", None)):
        item = case(output)
        lab = Harness(engine, item, tmp_path)
        lab.adapter.settings = lab.settings.model_copy(update={"execution": "simulated"})
        lab.adapter.fake = StubAdapter(lambda *args: StageResult(error_kind=ErrorKind.TIMEOUT))
        result = lab.run()
        assert (result.cause.code if result.cause else None) == expected


def outside(name, ecosystem="npm"):
    return {"name": name, "ecosystem": ecosystem, "purpose": "Feature", "reason": "No available package fits"}


def package_plan(item, declared=(), *, old=False):
    artifacts = dict(item["data"].artifacts)
    raw = json.loads(artifacts["plan"].content)
    raw["tasks"][-1]["allowed_files"] = ["**"]
    if not old:
        raw["outside_library"] = list(declared)
        raw["package_policy"] = "declared-v1"
    content = canonical_json(raw)
    artifacts["plan"] = artifacts["plan"].model_copy(
        update={"content": content, "sha256": hashlib.sha256(content).hexdigest()}
    )
    item["data"] = item["data"].model_copy(update={"artifacts": artifacts})


@pytest.mark.parametrize(
    ("path", "content", "name"),
    [
        ("package.json", '{"dependencies":{"socket.io":"1"}}', "socket.io"),
        ("package.json", '{"devDependencies":{"lodash.debounce":"1"}}', "lodash.debounce"),
        ("requirements-dev.txt", "new_package==1\n", "new-package"),
        ("Cargo.toml", '[dependencies]\nserde_json="1"\n', "serde-json"),
    ],
)
def test_submit_rejects_undeclared_package_in_live_workspace(engine, case, tmp_path, path, content, name):
    item = case()
    package_plan(item)
    lab = Harness(engine, item, tmp_path, edit=False)
    workspace = lab.workspace

    def changed(*args, **kwargs):
        snapshot = workspace(*args, **kwargs)
        (lab.copies[snapshot.volume] / path).write_text(content)
        return snapshot

    lab.adapter.workspace = changed
    with pytest.raises(OutputRejected) as caught:
        lab.run()
    assert [(p.path, p.code) for p in caught.value.problems] == [(f"{name} in {path}", "package_undeclared")]
    assert not tuple(item["output"].iterdir())


def test_plan_submission_refuses_existing_from_request_base_without_library(engine, case, tmp_path):
    item = case("plan", {"package.json": '{"dependencies":{"socket.io":"1"}}'})
    item["data"] = item["data"].model_copy(update={"task_key": None, "artifacts": {}})
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={"plan": {**PLAN, "outside_library": [outside("socket.io")]}},
    )
    with pytest.raises(OutputRejected) as caught:
        lab.run()
    assert [(p.path, p.code) for p in caught.value.problems] == [
        ("outside_library[0].name", "package_existing")
    ]
    assert "npm:socket.io" in lab.options[0]["prompt"](item["data"])


def test_repository_skill_uses_selected_app_folder(tmp_path):
    from aegisflow.context.skills import SelectedSkill
    from aegisflow.context.source_tree import SourceTree, TreeEntry

    class Tree:
        def paths(self):
            return tuple(TreeEntry(path=p, kind="file", size=1, blob_id="a" * 40) for p in files)

        def read(self, path, max_bytes):
            return files[path]

    files = {
        ".claude/skills/example/SKILL.md": b"root",
        "apps/web/.claude/skills/example/SKILL.md": b"web",
    }
    selected = SelectedSkill(
        id="example",
        source="repository",
        sha256="a" * 64,
        summary="example",
        reason="applies",
        folder="apps/web",
    )
    adapter = object.__new__(RoutedAdapter)
    adapter.config = _config_and_registry()[1]
    adapter.skill_roots = {}
    result = adapter._skills(cast(SourceTree, Tree()), (selected,), tmp_path)
    assert (result["example"][0] / "SKILL.md").read_bytes() == b"web"


@pytest.mark.parametrize("second_folder, expected", [("apps/web", "web"), ("apps/api", "root")])
def test_request_plan_selects_skill_folder_without_enabling_file_condition(
    engine, case, tmp_path, monkeypatch, second_folder, expected
):
    from aegisflow.context.config import Condition
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.stage_context import prepare_stage

    registry, config = _config_and_registry()
    stage = stage_for("review")
    skill = config.skills[0].model_copy(update={"stages": (stage,), "when": {}, "available": True})
    conditional = skill.model_copy(
        update={
            "id": "conditional",
            "function": "conditional",
            "when": {stage: Condition(task_files_any=("apps/web/**",))},
        }
    )
    prefix = tmp_path / "0" / stage
    for folder in (".claude/skills", "apps/web/.claude/skills", "apps/api"):
        (prefix / folder / skill.function if "skills" in folder else prefix / folder).mkdir(
            parents=True, exist_ok=True
        )
    files = {
        "package.json": '{"workspaces":["apps/*"]}',
        "apps/web/package.json": '{"name":"web"}',
        "apps/api/package.json": '{"name":"api"}',
        f".claude/skills/{skill.function}/SKILL.md": "---\ndescription: Root\n---\nroot\n",
        f"apps/web/.claude/skills/{skill.function}/SKILL.md": "---\ndescription: Web\n---\nweb\n",
    }
    item = case("review", files)
    item["config"] = config.model_copy(update={"skills": (skill, conditional)})
    artifacts = dict(item["data"].artifacts)
    plan = Plan.model_validate_json(artifacts["plan"].content)
    tasks = tuple(
        task.model_copy(update={"allowed_files": (f"{folder}/src/a.ts",)})
        for task, folder in zip(plan.tasks, ("apps/web", second_folder), strict=True)
    )
    plan = plan.model_copy(update={"tasks": tasks})
    content = canonical_json(plan.model_dump(mode="json"))
    artifacts["plan"] = StageArtifact(id="plan", sha256=hashlib.sha256(content).hexdigest(), content=content)
    item["data"] = item["data"].model_copy(update={"task_key": None, "artifacts": artifacts})

    def prepare(*args, **kwargs):
        context = prepare_stage(*args, **kwargs)
        assert {s.id for s in context.manifest.skills} == {skill.function}
        assert context.manifest.skills[0].folder == ("apps/web" if expected == "web" else "")
        return context

    monkeypatch.setattr(routed_adapter, "prepare_stage", prepare)
    monkeypatch.setattr(routed_adapter, "load_review_source", lambda *args, **kwargs: None)
    lab = Harness(
        engine,
        item,
        tmp_path,
        edit=False,
        drafts={"review": {"verdict": "approve", "must_fix": [], "follow_up": []}},
    )
    build = lab.build

    def inspect(**kwargs):
        assert set(kwargs["skills"]) == {skill.function}
        directory, _ = kwargs["skills"][skill.function]
        assert (directory / "SKILL.md").read_text().endswith(expected + "\n")
        return build(**kwargs)

    lab.adapter.build = inspect
    assert lab.run().error_kind is None
    assert len(lab.options) == 1


def test_ready_map_callback_reaches_cli_builder(engine, case, tmp_path, monkeypatch):
    from aegisflow.context.code_map import CodeMap
    from aegisflow.execution import stage_context
    from aegisflow.runtime.output import ToolOutput

    item = case("plan")
    item["data"] = item["data"].model_copy(update={"task_key": None})
    draft = {"tasks": [{**PLAN["tasks"][0], "criteria": []}], "required_suites": []}
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"plan": draft, "plan_md": "Plan"})
    lab.adapter.settings = lab.settings.model_copy(update={"code_map_prompt": "on"})

    def callback(kind, name, stop):
        return ToolOutput(0, "src/file.py:1 work", "", False, False)

    def ready(*args, **kwargs):
        assert kwargs["enabled"]
        kwargs["on_ready"](callback)
        return CodeMap(text="src/file.py:1 work", reason=None)

    monkeypatch.setattr(stage_context, "make_map", ready)
    assert lab.run().error_kind is None
    assert lab.options[0]["code_map"] is callback


def test_code_map_settings_are_captured_for_each_stage(engine, case, tmp_path, monkeypatch):
    from sqlalchemy import insert, update

    from aegisflow.context.code_map import CodeMap
    from aegisflow.db import tables as t
    from aegisflow.effective_settings import effective
    from aegisflow.execution import stage_context
    from aegisflow.runtime.output import ToolOutput

    seen = []

    def callback(kind, name, stop):
        return ToolOutput(0, "src/file.py:1 work", "", False, False)

    def make_map(*args, **kwargs):
        seen.append((kwargs["enabled"], kwargs["budget"]))
        if kwargs["enabled"]:
            kwargs["on_ready"](callback)
            return CodeMap(text="src/file.py:1 work")
        return CodeMap(text=None, reason="off")

    monkeypatch.setattr(stage_context, "make_map", make_map)
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting),
            [
                {"key": "code_map_prompt", "value": "on", "revision": 1, "changed_by": "owner"},
                {"key": "code_map_prompt_tokens", "value": 300, "revision": 1, "changed_by": "owner"},
            ],
        )
    item = case("plan")
    item["data"] = item["data"].model_copy(update={"task_key": None})
    draft = {"tasks": [{**PLAN["tasks"][0], "criteria": []}], "required_suites": []}
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"plan": draft, "plan_md": "Plan"})
    with engine.connect() as conn:
        claimed = lab.adapter.with_settings(effective(conn, lab.settings))
    with engine.begin() as conn:
        conn.execute(
            update(t.safe_setting).where(t.safe_setting.c.key == "code_map_prompt").values(value="off")
        )
    lab.adapter = claimed
    assert lab.run().error_kind is None
    assert seen == [(True, 300)]
    assert lab.options[0]["code_map"] is callback
    assert "src/file.py:1 work" in lab.options[0]["prompt"](item["data"])

    other = case("plan")
    other["data"] = other["data"].model_copy(update={"task_key": None})
    next_lab = Harness(engine, other, tmp_path, edit=False, drafts={"plan": draft, "plan_md": "Plan"})
    with engine.connect() as conn:
        next_lab.adapter = next_lab.adapter.with_settings(effective(conn, next_lab.settings))
    assert next_lab.run().error_kind is None
    assert seen[-1] == (False, 300)
    assert "code_map" not in next_lab.options[0]
    assert "src/file.py:1 work" not in next_lab.options[0]["prompt"](other["data"])


def test_eleventh_skill_is_dropped_and_recorded(engine, case, tmp_path, monkeypatch, request):
    from aegisflow.context.config import Skill, SkillSource
    from aegisflow.contracts.skills import MAX_STAGE_SKILLS
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.stage_context import prepare_stage
    from aegisflow.runtime import skills as runtime_skills
    from aegisflow.runtime.sandbox import Limits, Sandbox, build_spec
    from aegisflow.runtime.tree import import_tree

    docker_client = request.getfixturevalue("docker")
    sandbox_image = request.getfixturevalue("image")
    item = case()
    stage = item["data"].stage_id
    skill_root = tmp_path / "mounted-skills"
    configured = []
    for index in range(MAX_STAGE_SKILLS + 1):
        name = f"skill-{index:02}"
        directory = skill_root / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"{name}\n")
        configured.append(
            Skill(
                id=name,
                function=name,
                stages=(stage,),
                when={},
                requires=(),
                source=SkillSource(root="shared", path=name),
                sha256=skill_digest(directory),
                summary=name,
                available=True,
            )
        )
    item["config"] = item["config"].model_copy(update={"skills": tuple(configured)})
    observed = []

    def prepare(*args, **kwargs):
        context = prepare_stage(*args, **kwargs)
        observed.append(context.manifest)
        assert [entry.id for entry in context.manifest.skills] == [x.id for x in configured[:-1]]
        assert any(x.id == configured[-1].id and x.reason == "over_limit" for x in context.manifest.skipped)
        return context

    monkeypatch.setattr(routed_adapter, "prepare_stage", prepare)
    lab = Harness(engine, item, tmp_path)
    lab.adapter.skill_roots = {"shared": skill_root}
    build = lab.build

    def inspect(**kwargs):
        grant = Grant(
            install_id=docker_client.install_id,
            attempt_id="skill-limit-attempt",
            request_id="skill-limit-request",
            generation=1,
            policy_epoch=1,
            writable=False,
        )
        volume = runtime_skills.skills_volume(docker_client, grant, kwargs["skills"], image=sandbox_image)
        workspace = tmp_path / "volume-workspace"
        workspace.mkdir()
        snapshot = import_tree(docker_client, workspace, grant)
        box = Sandbox.start(
            docker_client, build_spec(grant, snapshot, Limits(), image=sandbox_image, skills=volume)
        )
        try:
            listed = box.run(("ls", "-1", "/skills"), 10)
            assert listed.exit_code == 0
            assert listed.stdout.splitlines() == [x.id for x in configured[:-1]]
        finally:
            box.close()
        prompt = kwargs["prompt"](item["data"])
        assert [prompt.index(f"/skills/{x.id}/SKILL.md") for x in configured[:-1]] == sorted(
            prompt.index(f"/skills/{x.id}/SKILL.md") for x in configured[:-1]
        )
        assert f"/skills/{configured[-1].id}/SKILL.md" not in prompt
        return build(**kwargs)

    lab.adapter.build = inspect
    assert lab.run().error_kind is None
    assert observed


def test_snapshot_before_k32_loads_and_runs(engine, case, tmp_path, monkeypatch, request):
    import yaml

    from aegisflow.context import agent_bundle, agent_versions
    from aegisflow.contracts.base import digest_of
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.stage_context import prepare_stage

    root, snapshot_settings = request.getfixturevalue("product")
    stage = stage_for("handoff")
    config_path = root / "config/skills.yaml"
    config_data = yaml.safe_load(config_path.read_text())
    config_data["skills"][0]["stages"] = [stage]
    config_path.write_text(yaml.safe_dump(config_data))
    bundle = agent_versions.installed_bundle(root, snapshot_settings)
    bundle = bundle.model_copy(
        update={
            "subject": bundle.subject.model_copy(
                update={"compiler": "d47d92f71e9c88be9e728f6a68b2e365d81be25a781cf1ba040f95323532584c"}
            )
        }
    )
    original_digest = digest_of(bundle)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        stored = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == bundle.version)
        ).one()
    config_path.write_text("skills: []\n")
    (tmp_path / "skills/sample/SKILL.md").write_text("Changed after pinning.\n")
    loaded = agent_versions.load(stored)
    assert loaded.version == bundle.version
    assert agent_bundle.content_digest(stored.content) == original_digest
    assert "order" not in loaded.config.skills[0].model_dump(mode="json")
    assert (loaded.skill_roots["shared"] / "sample/SKILL.md").read_text() == "Nội dung skill.\n"
    item = case()
    item["registry"] = loaded.registry
    item["config"] = loaded.config
    lab = Harness(engine, item, tmp_path)
    lab.adapter.skill_roots = loaded.skill_roots
    seen = []

    def prepare(*args, **kwargs):
        context = prepare_stage(*args, **kwargs)
        seen.extend(skill.id for skill in context.manifest.skills)
        return context

    monkeypatch.setattr(routed_adapter, "prepare_stage", prepare)
    assert lab.run().error_kind is None
    assert seen == ["sample"]
    assert set(lab.options[0]["skills"]) == {"sample"}


def test_link_diff_rejection_names_masked_path(engine, case, tmp_path):
    from aegisflow.context.projection import mask_secrets
    from aegisflow.runtime.diff import DiffRejected

    item = case()
    lab = Harness(engine, item, tmp_path)
    path = "src/" + "sk-" + "x" * 48

    def rejected(*args):
        raise DiffRejected("symlink", path)

    lab.adapter.diff = rejected
    result = lab.run()
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert result.cause is not None
    assert result.cause.code == "diff_symlink"
    assert result.cause.items == (mask_secrets(path.encode()).decode(),)
    assert not tuple(item["output"].iterdir())
