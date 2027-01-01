import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from aegisflow.contracts.entities import Scope
from aegisflow.orchestration.registry import (
    RegistryError,
    RequestFlags,
    StageRunKey,
    load_registry,
)

ROOT = Path(__file__).resolve().parents[3]
STAGES = {
    "context_pack",
    "intake",
    "system_design",
    "system_design_review",
    "plan",
    "scaffold_plan",
    "gate_plan",
    "reproduce",
    "ui_design",
    "ui_prototype",
    "design_check",
    "gate_design",
    "implement",
    "scaffold_code",
    "verify",
    "browser_qa",
    "security",
    "review",
    "open_pr",
    "gate_pr",
    "learn",
}
BACKEND = RequestFlags(touches_ui=False, touches_backend=True, has_approved_baseline=False)


@pytest.fixture
def registry():
    return load_registry(ROOT)


def test_exact_stages_and_workflows(registry):
    assert set(registry.stages) == STAGES
    assert set(registry.workflows) == {
        "small-change",
        "feature",
        "bugfix",
        "refactor",
        "ui-feature",
        "scaffold",
        "scaffold-design",
    }


@pytest.mark.parametrize(
    "workflow,ui,expected_skipped",
    [
        ("small-change", False, {"ui_design", "ui_prototype", "design_check", "gate_design", "browser_qa"}),
        ("refactor", True, {"ui_design", "ui_prototype", "design_check", "gate_design"}),
        ("ui-feature", True, set()),
    ],
)
def test_skips(registry, workflow, ui, expected_skipped):
    run = registry.resolve(
        workflow, RequestFlags(touches_ui=ui, touches_backend=not ui, has_approved_baseline=False)
    )
    assert {s.stage_id for s in run if s.skipped} == expected_skipped
    assert all(s.reason for s in run if s.skipped)


def test_verify_runs_in_both_scopes(registry):
    run = registry.resolve("feature", BACKEND)
    assert {s.scope for s in run if s.stage_id == "verify"} == {"task", "request"}


def test_reproduce_precedes_implement(registry):
    ids = [s.stage_id for s in registry.resolve("bugfix", BACKEND)]
    assert ids.index("reproduce") < ids.index("implement")


def test_ui_feature_requires_ui_task(registry):
    with pytest.raises(RegistryError) as e:
        registry.resolve("ui-feature", BACKEND)
    assert e.value.code == "missing_ui_task"


def test_approved_baseline_skips_design_only(registry):
    flags = RequestFlags(touches_ui=True, touches_backend=True, has_approved_baseline=True)
    run = registry.resolve("feature", flags)
    assert {s.stage_id for s in run if s.skipped} == {
        "ui_design",
        "ui_prototype",
        "design_check",
        "gate_design",
    }
    assert not next(s for s in run if s.stage_id == "browser_qa").skipped


def test_reproduce_is_task_scoped(registry):
    run = registry.resolve("bugfix", BACKEND)
    assert next(s for s in run if s.stage_id == "reproduce").scope == "task"
    ids = [s.stage_id for s in run]
    assert ids.index("gate_plan") < ids.index("reproduce") < ids.index("ui_design")


def test_stage_run_key_keeps_retests():
    task = StageRunKey(stage_id="verify", scope=Scope.TASK, task_id="t", revision=1, run_no=1)
    final = StageRunKey(stage_id="verify", scope=Scope.REQUEST, revision=1, run_no=1)
    retest = StageRunKey(stage_id="verify", scope=Scope.TASK, task_id="t", revision=1, run_no=2)
    assert len({task, final, retest}) == 3
    with pytest.raises(ValidationError):
        StageRunKey(stage_id="verify", scope=Scope.TASK, revision=1, run_no=1)


def test_clean_candidate_is_not_a_stage(registry):
    assert "clean_candidate" not in registry.stages


@pytest.fixture
def copied(tmp_path):
    shutil.copytree(ROOT / "workflows", tmp_path / "workflows")
    return tmp_path


def edit(root, filename, old, new):
    path = root / "workflows" / filename
    before = path.read_text(encoding="utf-8")
    after = before.replace(old, new)
    assert after != before
    path.write_text(after, encoding="utf-8")


@pytest.mark.parametrize(
    "filename,old,new,code",
    [
        ("stages.yaml", "    label: Ngữ cảnh", "    label: Ngữ cảnh\n    label: Trùng", "duplicate_key"),
        (
            "feature.yaml",
            "planning: [context_pack, intake, system_design, system_design_review, plan, gate_plan]",
            "planning: [absent]",
            "unknown_stage",
        ),
        (
            "feature.yaml",
            "per_task: [implement, verify]",
            "per_task: [implement, verify, implement]",
            "cycle",
        ),
        (
            "small-change.yaml",
            "planning: [context_pack, plan, gate_plan]",
            "planning: [plan, gate_plan]",
            "missing_input_source",
        ),
        ("stages.yaml", "max_tokens: 400000", "max_tokens: null", "unbounded_budget"),
        ("stages.yaml", "write_mode: isolated_copy", "write_mode: read_only", "write_not_allowed"),
        (
            "stages.yaml",
            "    role: developer",
            "    unexpected: true\n    role: developer",
            "invalid_contract",
        ),
        ("stages.yaml", "    label: Ngữ cảnh", "    label: &anchor Ngữ cảnh", "yaml_reference"),
        ("stages.yaml", "    label: Ngữ cảnh", "    label: *anchor", "yaml_reference"),
        ("stages.yaml", "    label: Ngữ cảnh", "    <<: {}\n    label: Ngữ cảnh", "yaml_reference"),
        (
            "stages.yaml",
            "inputs: [candidate, baseline, acceptance]",
            "inputs: [candidate, prototype, acceptance]",
            "missing_input_source",
        ),
        ("stages.yaml", "owner: api", "owner: llm", "invalid_contract"),
    ],
)
def test_invalid_yaml(copied, filename, old, new, code):
    edit(copied, filename, old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == code
    assert e.value.path.startswith("workflows/")
    assert new not in str(e.value)


@pytest.mark.parametrize(
    "content,code",
    [(None, "missing_file"), ("", "invalid_document"), ("[]", "invalid_document"), ("[", "invalid_yaml")],
)
def test_bad_documents(copied, content, code):
    path = copied / "workflows" / "feature.yaml"
    assert path.read_text(encoding="utf-8") != content
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert (e.value.code, e.value.path) == (code, "workflows/feature.yaml")


def test_digest(copied, registry):
    edit(copied, "stages.yaml", "stages:", "# comment\nstages:")
    assert load_registry(copied).digest == registry.digest
    edit(copied, "stages.yaml", "label: Ngữ cảnh", "label: Ngữ cảnh mới")
    assert load_registry(copied).digest != registry.digest


def test_small_change_and_absence(registry):
    run = registry.resolve("small-change", BACKEND)
    assert "intake" not in {s.stage_id for s in run}
    assert "reproduce" not in {s.stage_id for s in run}
    assert {o.name for o in registry.stages["plan"].conditional_outputs[0].outputs} == {
        "requirements",
        "acceptance",
    }
    workflow = registry.workflows["small-change"]
    assert workflow.budget.max_tokens == 800000
    assert workflow.budget.max_minutes == 90
    assert workflow.max_extra_attempts_per_request == 4


def test_immutability_and_roundtrips(registry):
    with pytest.raises(TypeError):
        registry.stages["other"] = registry.stages["plan"]
    with pytest.raises(ValidationError):
        registry.stages["plan"].label = "changed"
    with pytest.raises(TypeError):
        registry.workflows["feature"].final.when["verify"] = "request.touches_ui"
    models = [
        registry,
        BACKEND,
        *registry.stages.values(),
        *registry.workflows.values(),
        *registry.resolve("feature", BACKEND),
        StageRunKey(stage_id="verify", scope=Scope.REQUEST, revision=1, run_no=1),
    ]
    for model in models:
        assert type(model).model_validate(model.model_dump()) == model
        assert type(model).model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize("field", ["touches_ui", "touches_backend", "has_approved_baseline"])
def test_strict_flags(field):
    data = BACKEND.model_dump()
    data[field] = 1
    with pytest.raises(ValidationError):
        RequestFlags.model_validate(data)


@pytest.mark.parametrize(
    "old,new,code",
    [
        ("max_minutes: 30", "max_minutes: .inf", "unbounded_budget"),
        ("max_tokens: 400000", "max_tokens: true", "unbounded_budget"),
        ("max_minutes: 30", "max_minutes: 0", "unbounded_budget"),
        ("budget: {max_minutes: 5}", "budget: {max_minutes: 5, max_tokens: 10}", "unbounded_budget"),
        (
            "    label: Duyệt kế hoạch",
            "    budget: {max_minutes: 5}\n    label: Duyệt kế hoạch",
            "unbounded_budget",
        ),
        ("cli: {default: claude}", "cli: {default: claude, default: claude}", "duplicate_key"),
        (
            "{name: diff, class: blob, owner: llm}",
            "{name: checkpoint, class: system_ref, owner: worker}",
            "invalid_contract",
        ),
        ("class: blob, owner: llm", "class: unknown, owner: llm", "invalid_contract"),
        ("class: blob, owner: llm", "class: system_ref, owner: llm", "invalid_contract"),
        (
            "on_fail: {route: reproduce, max_rounds: 1}",
            "on_fail: {route: absent, max_rounds: 1}",
            "invalid_route",
        ),
        ("max_rounds: 2", "max_rounds: true", "invalid_contract"),
        ("inputs: [plan, acceptance, config]", "inputs: [plan, acceptance, missing]", "missing_input_source"),
        (
            "outputs: [{name: diff, class: blob, owner: llm}, "
            "{name: handoff, class: structured, owner: llm}]",
            "outputs: [{name: diff, class: blob, owner: llm}, {name: diff, class: blob, owner: llm}]",
            "invalid_contract",
        ),
    ],
)
def test_stage_contract_errors(copied, old, new, code):
    edit(copied, "stages.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == code


@pytest.mark.parametrize(
    "old,new,code",
    [
        ("request.touches_ui", "request.arbitrary", "invalid_contract"),
        ("per_task: [implement, verify]", "per_task: [verify, implement]", "missing_input_source"),
        (
            "planning: [context_pack, intake, system_design, system_design_review, plan, gate_plan]",
            "planning: [context_pack, system_design, system_design_review, plan, gate_plan]",
            "missing_input_source",
        ),
        ("max_extra_attempts_per_request: 4", "max_extra_attempts_per_request: true", "invalid_contract"),
        ("when: {browser_qa: request.touches_ui}", "when: {absent: request.touches_ui}", "unknown_stage"),
    ],
)
def test_workflow_contract_errors(copied, old, new, code):
    edit(copied, "feature.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == code


def test_needs_design_and_all_branches(registry):
    from itertools import product

    for workflow in registry.workflows:
        for ui, backend, baseline in product((False, True), repeat=3):
            flags = RequestFlags(touches_ui=ui, touches_backend=backend, has_approved_baseline=baseline)
            assert registry.needs_design(workflow, flags) == (ui and workflow != "refactor" and not baseline)
            if workflow == "ui-feature" and not ui:
                continue
            run = registry.resolve(workflow, flags)
            assert isinstance(run, tuple)
            assert all((s.reason is not None) == s.skipped for s in run)
            if workflow == "refactor":
                assert all(
                    "approved look" in s.reason for s in run if s.skipped and s.stage_id != "browser_qa"
                )


GENERATED_OUTPUTS = {"plan", "plan_md", "requirements", "acceptance", "diff", "handoff"}


def test_scaffold_keeps_every_gate_of_small_change(registry):
    replaced = {"scaffold_plan": "plan", "scaffold_code": "implement"}
    for ui in (False, True):
        flags = RequestFlags(touches_ui=ui, touches_backend=False, has_approved_baseline=False)
        ours = registry.resolve("scaffold", flags)
        assert [(replaced.get(s.stage_id, s.stage_id), s.scope, s.skipped) for s in ours] == [
            (s.stage_id, s.scope, s.skipped) for s in registry.resolve("small-change", flags)
        ]


def test_generated_workflows_limit_model_authorship(registry):
    from aegisflow.orchestration.registry import workflow_outputs

    assert [name for name, item in registry.workflows.items() if item.generated] == [
        "scaffold",
        "scaffold-design",
    ]
    for name, workflow in registry.workflows.items():
        for stage_id in (*workflow.planning, *workflow.after_plan, *workflow.per_task):
            stage = registry.stages[stage_id]
            for output in workflow_outputs(stage, name):
                if output.name in GENERATED_OUTPUTS:
                    expected = (
                        ("deterministic", "worker")
                        if workflow.generated and not (name == "scaffold-design" and stage_id == "intake")
                        else ("llm", "llm")
                    )
                    assert (stage.kind, output.owner) == expected


@pytest.mark.parametrize(
    "filename,old,new,code",
    [
        # Bước sinh mã không vào được workflow thường, model không vào được scaffold.
        ("feature.yaml", "per_task: [implement,", "per_task: [scaffold_code,", "invalid_contract"),
        (
            "feature.yaml",
            "system_design_review, plan,",
            "system_design_review, scaffold_plan,",
            "invalid_contract",
        ),
        ("scaffold.yaml", "per_task: [scaffold_code,", "per_task: [implement,", "invalid_contract"),
        ("scaffold.yaml", "generated: true", "generated: false", "invalid_contract"),
        ("small-change.yaml", "budget:", "generated: true\nbudget:", "invalid_contract"),
        # Cửa duyệt plan và kiểm tra cuối vẫn bắt buộc.
        ("scaffold.yaml", "scaffold_plan, gate_plan]", "scaffold_plan]", "missing_required_stage"),
        ("scaffold.yaml", "stages: [verify, browser_qa,", "stages: [browser_qa,", "missing_required_stage"),
        # Model không được khai output của mình là của worker.
        (
            "stages.yaml",
            "{name: diff, class: blob, owner: llm}",
            "{name: diff, class: blob, owner: worker}",
            None,
        ),
    ],
)
def test_generated_workflow_boundary(copied, filename, old, new, code):
    edit(copied, filename, old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == (code or "invalid_contract")


def test_other_workflows_still_need_a_repair_route(copied):
    # Bỏ bước mà on_fail của verify quay về: chỉ workflow generated được miễn.
    edit(
        copied,
        "stages.yaml",
        "on_fail: {route: implement, max_rounds: 2}",
        "on_fail: {route: learn, max_rounds: 2}",
    )
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert (e.value.code, e.value.path) == ("invalid_route", "workflows/small-change.yaml")


def test_failure_limits_and_output_ownership(registry):
    assert registry.stages["verify"].on_fail.max_rounds == 2
    assert registry.stages["design_check"].on_fail.max_rounds == 2
    assert registry.stages["browser_qa"].on_fail.max_rounds == 1
    assert registry.stages["review"].on_fail.max_rounds == 1
    assert registry.stages["reproduce"].on_fail.max_rounds == 1
    assert registry.stages["implement"].scope_error.max_rounds == 1
    for stage in registry.stages.values():
        assert isinstance(stage.inputs, tuple)
        if any(output.name in {"diff", "patch"} for output in stage.all_outputs):
            if stage.kind == "deterministic":  # sinh lại ra đúng kết quả cũ, nên không có lượt sửa
                assert stage.scope_error is None and stage.on_fail is None
                continue
            assert stage.scope_error is not None
            assert stage.scope_error.max_rounds == 1
        for output in stage.all_outputs:
            if output.classification == "system_ref":
                assert stage.kind != "llm"
                assert (
                    output.owner
                    == {"approval": "api", "checkpoint": "worker", "merge_receipt": "worker"}[output.name]
                )


def test_digest_uses_parsed_content(copied, registry):
    import hashlib

    import yaml

    from aegisflow.contracts.base import canonical_json

    files = {
        f"workflows/{p.name}": yaml.safe_load(p.read_text(encoding="utf-8"))
        for p in (copied / "workflows").glob("*.yaml")
    }
    assert registry.digest == hashlib.sha256(canonical_json(files)).hexdigest()
    path = copied / "workflows" / "stages.yaml"
    before = path.read_text(encoding="utf-8")
    after = yaml.safe_dump(yaml.safe_load(before), allow_unicode=True, sort_keys=True)
    assert after != before
    path.write_text(after.replace("\n", "\r\n"), encoding="utf-8")
    assert load_registry(copied).digest == registry.digest


def test_nested_roundtrips(registry):
    for stage in registry.stages.values():
        models = [*stage.all_outputs, *stage.conditional_outputs]
        models += [
            item for item in (stage.budget, stage.cli, stage.on_fail, stage.scope_error) if item is not None
        ]
        for model in models:
            assert type(model).model_validate(model.model_dump()) == model
            assert type(model).model_validate_json(model.model_dump_json()) == model
    for workflow in registry.workflows.values():
        for model in (workflow.design, workflow.final, *workflow.request_sources):
            assert type(model).model_validate(model.model_dump()) == model
            assert type(model).model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize(
    "old,new",
    [
        ("  context_pack:", "  '':"),
        ("write_mode: isolated_copy", "write_mode: arbitrary"),
        ("max_rounds: 2", "max_rounds: 0"),
    ],
)
def test_invalid_identifiers_modes_counts(copied, old, new):
    edit(copied, "stages.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "invalid_contract"


@pytest.mark.parametrize(
    "data",
    [
        {"scope": "request", "task_id": "t"},
        {"scope": "task", "task_id": ""},
        {"scope": "request", "revision": True},
        {"scope": "request", "run_no": 0},
        {"scope": "request", "stage_id": ""},
    ],
)
def test_invalid_run_key(data):
    with pytest.raises(ValidationError):
        StageRunKey.model_validate({"stage_id": "verify", "revision": 1, "run_no": 1, **data})


@pytest.mark.parametrize(
    "old,new",
    [
        ("max_rounds: 2", "max_rounds: 3"),
        ("on_fail: {route: implement, max_rounds: 1}", "on_fail: {route: implement, max_rounds: 2}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: implement, max_rounds: 2}"),
    ],
)
def test_retry_caps_cannot_be_raised(copied, old, new):
    edit(copied, "stages.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "invalid_contract"


def test_wrong_scope_in_workflow(copied):
    edit(copied, "feature.yaml", "per_task: [implement, verify]", "per_task: [security, implement, verify]")
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "invalid_scope"


@pytest.mark.parametrize("workflow", ["small-change", "feature", "bugfix", "refactor", "ui-feature"])
@pytest.mark.parametrize(
    "old,new",
    [
        (", gate_plan]", "]"),
        ("stages: [verify, browser_qa", "stages: [browser_qa"),
        ("open_pr, gate_pr, learn", "open_pr, learn"),
    ],
)
def test_required_safety_stages(copied, workflow, old, new):
    edit(copied, f"{workflow}.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "missing_required_stage"
    assert e.value.path == f"workflows/{workflow}.yaml"


@pytest.mark.parametrize(
    "old,new",
    [
        ("design_check, gate_design]", "design_check]"),
        (
            "when: {browser_qa: request.touches_ui}",
            "when: {browser_qa: request.touches_ui, verify: request.touches_ui}",
        ),
        (
            "when: {browser_qa: request.touches_ui}",
            "when: {browser_qa: request.touches_ui, gate_pr: request.needs_design}",
        ),
    ],
)
def test_safety_on_conditional_branches(copied, old, new):
    edit(copied, "feature.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "missing_required_stage"


@pytest.mark.parametrize(
    "old,new",
    [
        ("on_fail: {route: implement, max_rounds: 2}", "on_fail: {route: learn, max_rounds: 2}"),
        ("on_fail: {route: implement, max_rounds: 2}", "on_fail: {route: intake, max_rounds: 2}"),
        ("on_fail: {route: implement, max_rounds: 2}", "on_fail: {route: ui_design, max_rounds: 2}"),
        ("on_fail: {route: ui_prototype, max_rounds: 2}", "on_fail: {route: gate_plan, max_rounds: 2}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: absent, max_rounds: 1}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: learn, max_rounds: 1}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: intake, max_rounds: 1}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: ui_design, max_rounds: 1}"),
        ("scope_error: {route: implement, max_rounds: 1}", "scope_error: {route: gate_plan, max_rounds: 1}"),
    ],
)
def test_routes_must_be_available_non_gate_predecessors(copied, old, new):
    edit(copied, "stages.yaml", old, new)
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "invalid_route"
    assert e.value.path.startswith("workflows/")


@pytest.mark.parametrize("gate", ["gate_plan", "gate_design"])
def test_approval_cannot_move_after_repository_changes(copied, gate):
    edit(copied, "feature.yaml", f", {gate}]", "]")
    edit(copied, "feature.yaml", "open_pr, gate_pr", f"open_pr, {gate}, gate_pr")
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "missing_required_stage"


def test_design_retry_is_checked_only_when_source_runs(copied):
    edit(
        copied,
        "stages.yaml",
        "on_fail: {route: ui_prototype, max_rounds: 2}",
        "on_fail: {route: ui_design, max_rounds: 2}",
    )
    registry = load_registry(copied)
    assert any(s.stage_id == "design_check" and s.skipped for s in registry.resolve("feature", BACKEND))


def test_final_verification_cannot_follow_merge(copied):
    edit(copied, "feature.yaml", "stages: [verify, browser_qa", "stages: [browser_qa")
    edit(copied, "feature.yaml", "gate_pr, learn]", "gate_pr, verify, learn]")
    with pytest.raises(RegistryError) as e:
        load_registry(copied)
    assert e.value.code == "missing_required_stage"


def test_cli_rejects_legacy_fallback():
    from aegisflow.orchestration.registry import Cli

    with pytest.raises(ValidationError):
        Cli.model_validate({"default": "claude", "fallback": ["codex"]})


@pytest.mark.parametrize("workflow", ["feature", "ui-feature", "refactor"])
def test_system_design_planning_condition(registry, workflow):
    def resolved(scope):
        flags = RequestFlags(
            touches_ui=True,
            touches_backend=True,
            has_approved_baseline=False,
            design_choice="auto",
            design=scope,
        )
        return registry.resolve(workflow, flags)

    for scope, skipped in [("none", True), ("delta", False), ("full", False)]:
        stages = resolved(scope)
        ids = [stage.stage_id for stage in stages]
        assert ids.index("intake") + 1 == ids.index("system_design")
        assert ids.index("system_design") < ids.index("system_design_review") < ids.index("plan")
        stage = stages[ids.index("system_design")]
        assert stage.skipped is skipped
        assert stage.reason == ("condition false: request.needs_system_design" if skipped else None)
    assert registry.condition("request.needs_system_design", workflow, BACKEND) is None


@pytest.mark.parametrize("workflow", ["feature", "ui-feature", "refactor"])
@pytest.mark.parametrize(
    ("scope", "large", "review_skipped"),
    [("full", False, False), ("delta", True, False), ("delta", False, True), ("none", True, True)],
)
def test_system_design_review_resolves_after_design_with_exact_condition_reason(
    registry, workflow, scope, large, review_skipped
):
    flags = RequestFlags(
        touches_ui=True,
        touches_backend=True,
        has_approved_baseline=False,
        design_choice="auto",
        design=scope,
        design_large=large,
    )
    stages = registry.resolve(workflow, flags)
    ids = [stage.stage_id for stage in stages]
    assert ids.index("system_design_review") == ids.index("system_design") + 1
    assert ids.index("system_design_review") < ids.index("plan")
    review = stages[ids.index("system_design_review")]
    assert review.skipped is review_skipped
    assert review.reason == ("condition false: request.needs_design_review" if review_skipped else None)


@pytest.mark.parametrize("workflow", ["feature", "ui-feature", "refactor"])
def test_design_review_is_absent_until_design_choice_is_resolved(registry, workflow):
    flags = RequestFlags(touches_ui=True, touches_backend=True, has_approved_baseline=False)
    ids = [stage.stage_id for stage in registry.resolve(workflow, flags)]
    assert "system_design" not in ids
    assert "system_design_review" not in ids


@pytest.mark.parametrize("workflow", ["bugfix", "small-change", "scaffold"])
def test_system_design_absent_from_other_workflows(registry, workflow):
    assert "system_design" not in registry.workflows[workflow].planning


@pytest.mark.parametrize("workflow", ["feature", "ui-feature", "refactor"])
def test_legacy_and_new_planning_indices(registry, workflow):
    legacy = RequestFlags(touches_ui=True, touches_backend=True, has_approved_baseline=False)
    assert "system_design" not in [stage.stage_id for stage in registry.resolve(workflow, legacy)]
    old_steps = registry.expand(workflow, legacy, {"first": ()})
    assert [step.stage_id for step in old_steps[:4]] == ["context_pack", "intake", "plan", "gate_plan"]
    for scope in (None, "none", "delta", "full"):
        flags = legacy.model_copy(update={"design_choice": "skip", "design": scope})
        steps = registry.expand(workflow, flags, {"first": ()})
        assert [step.stage_id for step in steps[:6]] == [
            "context_pack",
            "intake",
            "system_design",
            "system_design_review",
            "plan",
            "gate_plan",
        ]
        assert steps[2].skipped is (scope == "none")
        assert steps[3].skipped is (scope in ("none", "delta"))
        assert [(step.stage_id, step.task_key) for step in old_steps] == [
            (step.stage_id, step.task_key)
            for step in steps
            if step.stage_id not in ("system_design", "system_design_review")
        ]


def test_system_design_contract_is_read_only(registry):
    stage = registry.stages["system_design"]
    assert (stage.kind, stage.scope, stage.write_mode) == ("llm", Scope.REQUEST, "read_only")
    assert set(stage.inputs) == {"request", "context_pack", "requirements", "acceptance", "repo_base"}
    assert set(stage.optional_inputs) == {"feedback", "approved_system_design"}
    assert [(output.name, output.classification, output.owner) for output in stage.outputs] == [
        ("system_design", "structured", "llm")
    ]
    assert stage.budget is not None and stage.budget.max_tokens and stage.budget.max_minutes


def test_scaffold_design_generated_outputs_are_confined(registry):
    from aegisflow.orchestration.registry import workflow_outputs

    workflow = registry.workflows["scaffold-design"]
    assert workflow.generated
    assert workflow.planning == (
        "context_pack",
        "intake",
        "system_design",
        "system_design_review",
        "scaffold_plan",
        "gate_plan",
    )
    assert {o.name for o in workflow_outputs(registry.stages["scaffold_plan"], workflow.name)} == {
        "plan",
        "plan_md",
    }
    assert {o.name for o in workflow_outputs(registry.stages["intake"], workflow.name)} == {
        "requirements",
        "acceptance",
        "intake_facts",
    }
