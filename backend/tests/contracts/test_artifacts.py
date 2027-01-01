import json
from collections.abc import Mapping
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from aegisflow.contracts.artifacts import (
    ARTIFACT_KINDS,
    BLOB_KINDS,
    SYSTEM_OWNERS,
    Acceptance,
    ArtifactEnvelope,
    ArtifactError,
    DesignCheck,
    Plan,
    RepoPath,
    SystemRecord,
    SystemRef,
    Verify,
    check_criterion_producers,
    parse_artifact,
    requires_head,
    validate_plan,
    validate_verify,
    verify_system_ref,
)
from aegisflow.contracts.base import Contract, digest_of
from aegisflow.orchestration.registry import RegistryError, RequestFlags, load_registry

SHA = "a" * 64
HEAD = "b" * 40


def criterion(**changes: Any) -> dict[str, Any]:
    return dict(
        id="AC-1",
        text="Works",
        how_to_check="test",
        required=True,
        expected="Pass",
        producer="worker",
        scope="request",
        check_revision=1,
        evidence_source="verify",
        test={"suite": "unit", "test_id": "test_works"},
        **changes,
    )


def task(**changes: Any) -> dict[str, Any]:
    data = dict(
        key="TASK-1",
        title="Implement",
        goal="Works",
        allowed_files=["backend/**/*.py"],
        depends_on=[],
        tests=["unit"],
        criteria=["AC-1"],
        touches_ui=False,
        touches_backend=True,
        risk="low",
        skills=[],
    )
    return data | changes


def plan(**changes: Any) -> dict[str, Any]:
    data = dict(
        version=1,
        digest=SHA,
        base_sha=HEAD,
        workflow="feature",
        acceptance_digest=digest_of(Acceptance.model_validate({"criteria": (criterion(),)})),
        config_digest=SHA,
        tasks=[task()],
        required_suites=["unit"],
        missing_skills=[],
    )
    return data | changes


def suite(**changes: Any) -> dict[str, Any]:
    return dict(id="unit", executed=1, passed=1, failed=0, skipped=0, test_ids=["test_works"]) | changes


def verify(**changes: Any) -> dict[str, Any]:
    return (
        dict(
            scope="request",
            snapshot_id="snapshot",
            head_sha=HEAD,
            commands=[dict(cmd="pytest", exit_code=0, duration_s=1.0, output_tail="ok")],
            suites=[suite()],
            passed=True,
        )
        | changes
    )


def envelope(**changes: Any) -> dict[str, Any]:
    return (
        dict(
            id="artifact",
            kind="plan",
            schema_version=1,
            project_id="project",
            request_id="request",
            scope="request",
            stage_run_id="run",
            attempt_id="attempt",
            base_sha=HEAD,
            snapshot_id="snapshot",
            sha256=SHA,
            created_at="2026-12-23T00:00:00Z",
        )
        | changes
    )


def samples() -> dict[str, dict[str, Any]]:
    return {
        "acceptance": {"criteria": [criterion()]},
        "system_design": {
            "stack": [],
            "components": [],
            "connections": [],
            "data": [],
            "api": [],
            "layout": [],
            "decisions": [
                {
                    "id": "decision-1",
                    "choice": "Keep the current stack",
                    "alternatives": "Replace it",
                    "reason": "Fits the request",
                }
            ],
            "assumptions": [],
            "scope": "full",
            "designer": "worker",
        },
        "context_pack": dict(
            base_sha=HEAD,
            summary="Python",
            tree=["backend/main.py"],
            symbols={"backend/main.py": ["run"]},
            commands={"test": "pytest"},
            rule_sources=[{"path": "AGENTS.md", "sha256": SHA}],
            size_bytes=10,
            config_digest=SHA,
            extractor_version="1",
            design_system=dict(
                token_sources=[], tokens={"color": "blue"}, components=[], preview_mode="route"
            ),
            stack=dict(
                lang=["python"],
                framework=[{"name": "pydantic", "version": "2"}],
                ui=[],
                db=[],
                test=["pytest"],
                signals=[{"source": "backend/main.py", "evidence": "Python"}],
            ),
        ),
        "plan": plan(),
        "repro": dict(
            test_id="test_bug",
            file="tests/test_bug.py",
            test_sha256=SHA,
            command="pytest",
            exit_code=1,
            failure_signature="assertion",
            output_tail="failed",
            failed_before_fix=True,
        ),
        "tokens": dict(
            used={"color": "blue"}, proposed=[dict(name="color", value="blue", why="contrast")], digest=SHA
        ),
        "prototype": dict(
            mode="route",
            preview_urls=["http://localhost/preview"],
            states=["ready"],
            components={"reused": ["Button"], "created": [{"name": "View", "path": "web/view.tsx"}]},
            preview_only_files=["web/preview.tsx"],
            changes=[{"path": "web/view.tsx", "task_key": "TASK-1"}],
            patch_sha256=SHA,
            snapshot_id="snapshot",
        ),
        "design_check": dict(
            hardcoded_values=[],
            axe=[],
            console_errors=[],
            screenshots=[dict(comparison_key="ready", path="shots/ready.png", sha256=SHA)],
            passed=True,
        ),
        "browser_qa": dict(
            baseline_digest=SHA,
            routes=[
                dict(
                    url="http://localhost/view",
                    console_errors=[],
                    request_errors=[],
                    axe=[],
                    screenshot=dict(comparison_key="ready", path="shots/ready.png", sha256=SHA),
                )
            ],
            visual_diff=[
                dict(comparison_key="ready", actual_sha256=SHA, expected_sha256=SHA, ratio=0.0, passed=True)
            ],
            criteria=[dict(id="AC-1", result="pass", note="Works")],
            passed=True,
        ),
        "handoff": dict(
            task_key="TASK-1",
            changed_files=["backend/main.py"],
            decisions=["Use contract"],
            open_questions=[],
            tests_added=["test_works"],
        ),
        "verify": verify(),
        "security": dict(findings=[], llm_notes="No findings", passed=True),
        "review": dict(verdict="approve", must_fix=[], follow_up=[dict(title="Improve docs", why="Clarity")]),
        "evidence": dict(
            base_sha=HEAD,
            head_sha=HEAD,
            plan_digest=SHA,
            config_digest=SHA,
            task_checkpoints=["checkpoint"],
            criteria=[dict(id="AC-1", task_keys=["TASK-1"], artifact_ids=["verify"], result="pass")],
            verify_id="verify",
            security_id="security",
            review_id="review",
            digest=SHA,
        ),
        "pr": dict(
            repo="owner/repo",
            branch="feature",
            base_sha=HEAD,
            head_sha=HEAD,
            evidence_digest=SHA,
            url="https://example.test/pr/1",
            number=1,
        ),
        "lessons": dict(
            lessons=[dict(text="Pin evidence", scope="project", evidence=["verify"])],
            proposals=[dict(target="rules", change="Pin version")],
        ),
    }


@pytest.mark.parametrize("kind", tuple(samples()))
def test_all_artifacts_round_trip_and_forbid_extra(kind: str) -> None:
    model = parse_artifact(kind, json.dumps(samples()[kind]).encode())
    assert isinstance(model, Contract)
    assert type(model).model_validate(model.model_dump()) == model
    assert type(model).model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        type(model).model_validate(model.model_dump() | {"unexpected": True})
    with pytest.raises(ValidationError):
        model.__setattr__(next(iter(type(model).model_fields)), None)


def test_task_scope_requires_task_id() -> None:
    assert ArtifactEnvelope.model_validate(envelope(scope="task", task_id="task")).task_id == "task"
    with pytest.raises(ValidationError):
        ArtifactEnvelope.model_validate(envelope(scope="task"))


def test_request_scope_forbids_task_id() -> None:
    model = ArtifactEnvelope.model_validate(envelope())
    assert model.task_id is None
    assert ArtifactEnvelope.model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        ArtifactEnvelope.model_validate(envelope(task_id="task"))


@pytest.mark.parametrize(
    "path",
    [
        "../x",
        "/etc/x",
        "C:\\x",
        ".git/config",
        "x/.GIT/config",
        "",
        ".",
        "x//a",
        "x/./a",
        "x/../a",
        "C:x",
        "a\\b",
        "a\x00b",
        "a\nb",
        "a\x7fb",
        "x/*.py",
        "a/?",
    ],
)
def test_plan_rejects_escape_path(path: str) -> None:
    assert TypeAdapter(RepoPath).validate_python("backend/main.py") == "backend/main.py"
    with pytest.raises(ValidationError):
        TypeAdapter(RepoPath).validate_python(path)


def test_globs_only_in_allowed_files() -> None:
    assert Plan.model_validate(plan()).tasks[0].allowed_files == ("backend/**/*.py",)
    for path in ("../*", ".git/*", "/x/*"):
        with pytest.raises(ValidationError):
            Plan.model_validate(plan(tasks=[task(allowed_files=[path])]))


def test_plan_rejects_dependency_cycle() -> None:
    assert Plan.model_validate(plan(tasks=[task(), task(key="TASK-2", depends_on=["TASK-1"])]))
    for tasks in (
        [task(depends_on=["TASK-1"])],
        [task(depends_on=["TASK-9"])],
        [task(), task()],
        [task(depends_on=["TASK-2"]), task(key="TASK-2", depends_on=["TASK-1"])],
    ):
        with pytest.raises(ValidationError):
            Plan.model_validate(plan(tasks=tasks))


def test_plan_rejects_uncovered_required_criterion() -> None:
    acceptance = Acceptance.model_validate({"criteria": (criterion(),)})
    validate_plan(Plan.model_validate(plan()), acceptance)
    for data in (
        plan(tasks=[task(criteria=[])]),
        plan(acceptance_digest="c" * 64),
        plan(tasks=[task(criteria=["unknown"])]),
    ):
        with pytest.raises(ArtifactError):
            validate_plan(Plan.model_validate(data), acceptance)


def test_plan_ui_consistency() -> None:
    ui = dict(routes=["/requests/1"], states=["ready"], new_components=[], preview_files=[])
    assert Plan.model_validate(plan(tasks=[task(touches_ui=True, ui=ui)]))
    for data in (task(touches_ui=True), task(ui=ui)):
        with pytest.raises(ValidationError):
            Plan.model_validate(plan(tasks=[data]))


def test_verify_zero_tests_cannot_pass() -> None:
    validate_verify(Verify.model_validate(verify()), ("unit",))
    for data in (verify(suites=[suite(executed=0, passed=0)]), verify(suites=[])):
        with pytest.raises(ValidationError):
            Verify.model_validate(data)
    for suites in ([suite(id="other")], [suite(executed=0, passed=0), suite(id="other")]):
        with pytest.raises(ArtifactError):
            validate_verify(Verify.model_validate(verify(suites=suites)), ("unit",))


@pytest.mark.parametrize(
    "data",
    [
        verify(suites=[suite(executed=2)]),
        verify(suites=[suite(passed=0, failed=1)]),
        verify(head_sha=None),
        verify(commands=[dict(cmd="pytest", exit_code=None, duration_s=1, output_tail="")]),
        verify(commands=[dict(cmd="pytest", exit_code=1, duration_s=1, output_tail="failed")]),
        verify(suites=[suite(executed=True)]),
        verify(passed=1),
    ],
)
def test_verify_contradictions(data: dict[str, Any]) -> None:
    assert Verify.model_validate(verify(scope="task", head_sha=None))
    with pytest.raises(ValidationError):
        Verify.model_validate(data)


def test_review_approve_requires_empty_must_fix() -> None:
    issue = dict(task_key="TASK-1", file="backend/main.py", problem="Bug", fix="Fix it")
    cls = ARTIFACT_KINDS["review"]
    assert cls.model_validate(dict(verdict="changes", must_fix=[issue], follow_up=[]))
    for data in (
        dict(verdict="approve", must_fix=[issue], follow_up=[]),
        dict(verdict="changes", must_fix=[], follow_up=[]),
    ):
        with pytest.raises(ValidationError):
            cls.model_validate(data)


def test_evidence_requires_head_sha() -> None:
    data = samples()["evidence"]
    assert ARTIFACT_KINDS["evidence"].model_validate(data)
    with pytest.raises(ValidationError):
        ARTIFACT_KINDS["evidence"].model_validate({k: v for k, v in data.items() if k != "head_sha"})
    for kind in ("evidence", "verify", "browser_qa", "security", "review", "pr"):
        assert requires_head(kind)
        assert ArtifactEnvelope.model_validate(envelope(kind=kind, head_sha=HEAD))
        with pytest.raises(ValidationError):
            ArtifactEnvelope.model_validate(envelope(kind=kind))
    assert not requires_head("plan")
    assert ArtifactEnvelope.model_validate(envelope(kind="verify", scope="task", task_id="task"))


@pytest.mark.parametrize(
    ("kind", "changes"),
    [
        ("repro", {"failed_before_fix": False}),
        ("repro", {"exit_code": 0}),
        ("design_check", {"console_errors": ["error"]}),
        ("design_check", {"hardcoded_values": [dict(file="web/app.tsx", line=1, value="red")]}),
        ("design_check", {"axe": [dict(rule="contrast", impact="serious", target="button")]}),
        ("browser_qa", {"criteria": [dict(id="AC-1", result="fail", note="failed")]}),
        ("browser_qa", {"criteria": [dict(id="AC-1", result="unverified", note="missing")]}),
        (
            "browser_qa",
            {
                "visual_diff": [
                    dict(
                        comparison_key="ready",
                        actual_sha256=SHA,
                        expected_sha256=SHA,
                        ratio=0.2,
                        passed=False,
                    )
                ]
            },
        ),
        (
            "security",
            {
                "findings": [
                    dict(
                        tool="semgrep",
                        rule="rule",
                        file="backend/main.py",
                        line=1,
                        severity="high",
                        status="open",
                    )
                ]
            },
        ),
    ],
)
def test_reports_reject_false_success(kind: str, changes: dict[str, Any]) -> None:
    cls = ARTIFACT_KINDS[kind]
    assert cls.model_validate(samples()[kind])
    with pytest.raises(ValidationError):
        cls.model_validate(samples()[kind] | changes)
    if kind != "repro":
        assert cls.model_validate(samples()[kind] | changes | {"passed": False})


def test_browser_route_errors_cannot_pass() -> None:
    data = samples()["browser_qa"]
    for field in ("console_errors", "request_errors", "axe"):
        route = dict(data["routes"][0])
        route[field] = (
            [dict(rule="contrast", impact="serious", target="button")] if field == "axe" else ["error"]
        )
        with pytest.raises(ValidationError):
            ARTIFACT_KINDS["browser_qa"].model_validate(data | {"routes": [route]})


def test_criterion_producer_required() -> None:
    acceptance = Acceptance.model_validate({"criteria": (criterion(),)})
    assert check_criterion_producers(acceptance, ("worker",)) == ()
    assert check_criterion_producers(acceptance, ()) == ("AC-1",)
    for field in ("producer", "scope", "check_revision", "evidence_source", "test"):
        data = criterion()
        del data[field]
        with pytest.raises(ValidationError):
            Acceptance.model_validate({"criteria": (data,)})
    data = criterion()
    data.update(required=False, producer=None)
    assert check_criterion_producers(Acceptance.model_validate({"criteria": (data,)}), ()) == ()


@pytest.mark.parametrize(
    ("kind", "details"),
    [
        (
            "metric",
            dict(
                unit="ms",
                comparator="<=",
                threshold=100,
                measurement_scope="request",
                sample="fixed-fixture",
                environment="offline",
            ),
        ),
        ("manual", dict(authorized_actor="owner", observation="Inspect layout", receipt_scope="snapshot")),
    ],
)
def test_criterion_checks_are_pinned(kind: str, details: dict[str, Any]) -> None:
    data = criterion()
    data.update(how_to_check=kind, test=None)
    data[kind] = details
    model = Acceptance.model_validate({"criteria": (data,)})
    assert Acceptance.model_validate_json(model.model_dump_json()) == model
    for field in details:
        broken = details.copy()
        del broken[field]
        with pytest.raises(ValidationError):
            Acceptance.model_validate({"criteria": (data | {kind: broken},)})
    if kind == "metric":
        with pytest.raises(ValidationError):
            Acceptance.model_validate(
                {"criteria": (data | {kind: details | {"comparator": "approximately"}},)}
            )


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        ("unknown", b"{}"),
        ("plan.json", b"{}"),
        ("acceptance", b"\xff"),
        ("acceptance", b'{"criteria":[],"criteria":[]}'),
        ("tokens", b'{"used":{"x":NaN},"proposed":[],"digest":"x"}'),
        ("tokens", b'{"used":{"x":Infinity}}'),
        ("tokens", b'{"used":{"x":-Infinity}}'),
        ("tokens", b'{"used":{"x":1e999}}'),
        ("acceptance", b" " * (5 * 1024 * 1024 + 1)),
        ("acceptance", b"{"),
        ("acceptance", b"[]"),
    ],
)
def test_parser_rejects_unsafe_input_without_echo(kind: str, raw: bytes) -> None:
    with pytest.raises(ArtifactError) as caught:
        parse_artifact(kind, raw)
    assert str(caught.value) == caught.value.code
    assert caught.value.__cause__ is None


def system_ref(kind: str = "approval") -> SystemRef:
    return SystemRef.model_validate(
        dict(
            kind=kind,
            record_id="record",
            project_id="project",
            request_id="request",
            stage_run_id="run",
            revision=1,
            digest=SHA,
        )
    )


def record(ref: SystemRef) -> SystemRecord:
    return SystemRecord.model_validate(
        ref.model_dump()
        | dict(
            producer=SYSTEM_OWNERS[ref.kind],
            actor_id="owner",
            authorized_actor_id="owner",
            gate_run_id="run" if ref.kind == "approval" else None,
            active=True,
        )
    )


@pytest.mark.parametrize("kind", ["approval", "merge_receipt", "checkpoint"])
def test_fake_gate_output_denied(kind: str) -> None:
    ref = system_ref(kind)
    loaded = record(ref)
    assert SystemRef.model_validate_json(ref.model_dump_json()) == ref
    assert SystemRecord.model_validate_json(loaded.model_dump_json()) == loaded
    verify_system_ref(ref, loaded, producer=SYSTEM_OWNERS[ref.kind])
    for producer in ("cli", "claude", "codex"):
        with pytest.raises(ArtifactError):
            verify_system_ref(ref, loaded, producer=producer)
    with pytest.raises(ArtifactError):
        verify_system_ref(ref, None, producer=SYSTEM_OWNERS[ref.kind])


@pytest.mark.parametrize(
    "changes",
    [
        dict(actor_id="other"),
        dict(gate_run_id="other"),
        dict(project_id="other"),
        dict(request_id="other"),
        dict(stage_run_id="other"),
        dict(record_id="other"),
        dict(revision=2),
        dict(digest="c" * 64),
        dict(kind="checkpoint", producer="worker", gate_run_id=None),
        dict(active=False),
        dict(producer="worker"),
    ],
)
def test_system_ref_binds_trusted_record(changes: dict[str, Any]) -> None:
    ref = system_ref()
    bad = SystemRecord.model_validate(record(ref).model_dump() | changes)
    with pytest.raises(ArtifactError):
        verify_system_ref(ref, bad, producer="api")


def test_every_registry_output_has_schema() -> None:
    registry = load_registry(Path(__file__).resolve().parents[3])
    seen: set[str] = set()
    for workflow in registry.workflows:
        for ui, backend, baseline in product((False, True), repeat=3):
            flags = RequestFlags(
                touches_ui=ui,
                touches_backend=backend,
                has_approved_baseline=baseline,
                design_choice="always",
                design="full",
            )
            try:
                resolved = registry.resolve(workflow, flags)
            except RegistryError as error:
                assert error.code == "missing_ui_task" and workflow == "ui-feature" and not ui
                continue
            available = {
                source.name
                for source in registry.workflows[workflow].request_sources
                if (source.origin != "approved_baseline" or baseline)
                and (source.when is None or registry.condition(source.when, workflow, flags))
            }
            final_start = len(resolved) - len(registry.workflows[workflow].final.stages)
            for index, run in enumerate(resolved):
                if index == final_start:
                    assert {"diff", "handoff", "checkpoint"} <= available
                    available.add("candidate")
                    if registry.workflows[workflow].baseline_from_base:
                        assert "repo_base" in available
                        available.add("baseline")
                if run.skipped:
                    continue
                stage = registry.stages[run.stage_id]
                assert all(name.split(".")[0] in available for name in stage.inputs)
                outputs = stage.outputs + tuple(
                    output
                    for group in stage.conditional_outputs
                    if group.workflow == workflow
                    for output in group.outputs
                )
                for output in outputs:
                    classes = (
                        output.name in ARTIFACT_KINDS,
                        output.name in BLOB_KINDS,
                        output.name in SYSTEM_OWNERS,
                    )
                    assert sum(classes) == 1
                    assert output.classification == (
                        "structured" if classes[0] else "blob" if classes[1] else "system_ref"
                    )
                    if classes[0]:
                        assert issubclass(ARTIFACT_KINDS[output.name], Contract)
                        assert output.owner == ("worker" if stage.kind == "deterministic" else "llm")
                    elif classes[1]:
                        assert ArtifactEnvelope.model_validate(envelope(kind=output.name))
                        assert output.owner == ("worker" if stage.kind == "deterministic" else "llm")
                    else:
                        assert output.owner == SYSTEM_OWNERS[output.name]
                        ref = system_ref(output.name)
                        verify_system_ref(ref, record(ref), producer=output.owner)
                    seen.add(output.name)
                    available.add(output.name)
                if stage.kind == "gate" and "prototype" in stage.inputs:
                    available.add("baseline")
    declared = {output.name for stage in registry.stages.values() for output in stage.all_outputs}
    assert seen == declared
    assert set(ARTIFACT_KINDS) | set(BLOB_KINDS) | set(SYSTEM_OWNERS) == seen


def test_nested_contracts_round_trip() -> None:
    def check(value: Any) -> None:
        if isinstance(value, Contract):
            assert type(value).model_validate(value.model_dump()) == value
            assert type(value).model_validate_json(value.model_dump_json()) == value
            assert type(value).model_json_schema()["additionalProperties"] is False
            for field in type(value).model_fields:
                check(getattr(value, field))
        elif isinstance(value, Mapping):
            for item in value.values():
                check(item)
        elif isinstance(value, tuple):
            for item in value:
                check(item)
        else:
            assert not isinstance(value, (dict, list))

    data = samples()
    data["plan"]["tasks"][0].update(
        touches_ui=True,
        ui=dict(
            routes=["/requests/1"],
            states=["ready"],
            new_components=["web/view.tsx"],
            preview_files=["web/preview.tsx"],
        ),
        skills=[
            dict(
                id="skill",
                stage=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
                reason="Python",
                source="plan",
                cli="codex",
                sha256=SHA,
            )
        ],
    )
    data["plan"]["missing_skills"] = [dict(stack_item="Python", note="Install skill")]
    data["design_check"].update(
        passed=False,
        hardcoded_values=[dict(file="web/view.tsx", line=1, value="red")],
        axe=[dict(rule="contrast", impact="serious", target="button")],
    )
    data["security"].update(
        passed=False,
        findings=[
            dict(tool="semgrep", rule="rule", file="backend/main.py", line=1, severity="high", status="open")
        ],
    )
    data["review"].update(
        verdict="changes",
        must_fix=[dict(task_key="TASK-1", file="backend/main.py", problem="Bug", fix="Fix it")],
    )
    for kind, payload in data.items():
        check(parse_artifact(kind, json.dumps(payload).encode()))
    check(ArtifactEnvelope.model_validate(envelope()))
    check(record(system_ref()))


def test_map_and_sequence_mutability() -> None:
    source = samples()["context_pack"]
    model = ARTIFACT_KINDS["context_pack"].model_validate(source)
    source["tree"].append("new.py")
    source["symbols"]["backend/main.py"].append("new_symbol")
    source["commands"]["test"] = "changed"
    dumped = model.model_dump()
    assert dumped["tree"] == ("backend/main.py",)
    assert dumped["symbols"]["backend/main.py"] == ("run",)
    assert dumped["commands"]["test"] == "pytest"
    for field in ("commands", "symbols"):
        with pytest.raises(TypeError):
            getattr(model, field)["new"] = "changed"
    tokens: Any = ARTIFACT_KINDS["tokens"].model_validate(samples()["tokens"])
    with pytest.raises(TypeError):
        tokens.used["color"] = "changed"


@pytest.mark.parametrize("field", ["suite", "test_id"])
def test_test_criterion_requires_suite_and_test_id(field: str) -> None:
    data = criterion()
    del data["test"][field]
    with pytest.raises(ValidationError):
        Acceptance.model_validate({"criteria": (data,)})


def test_optional_criterion_does_not_need_plan_coverage() -> None:
    data = criterion()
    data.update(required=False)
    acceptance = Acceptance.model_validate({"criteria": (data,)})
    validate_plan(
        Plan.model_validate(plan(tasks=[task(criteria=[])], acceptance_digest=digest_of(acceptance))),
        acceptance,
    )
    with pytest.raises(ValidationError):
        Acceptance.model_validate({"criteria": (criterion(), criterion())})
    with pytest.raises(ValidationError):
        Acceptance.model_validate({"criteria": (criterion() | {"required": 1},)})


def test_failed_verify_may_report_missing_required_suite() -> None:
    failed = Verify.model_validate(verify(passed=False, suites=[]))
    validate_verify(failed, ("unit",))
    with pytest.raises(ValidationError):
        Verify.model_validate(verify(suites=[suite(), suite()]))


@pytest.mark.parametrize(
    "kind",
    [
        "security",
        "browser_qa",
        "review",
        "evidence",
        "pr",
        "design_check",
        "prototype",
        "repro",
        "context_pack",
        "handoff",
    ],
)
def test_nested_paths_use_safe_repo_path(kind: str) -> None:
    data = samples()[kind]
    if kind == "security":
        data.update(
            passed=False,
            findings=[
                dict(tool="semgrep", rule="rule", file="../escape", line=1, severity="low", status="open")
            ],
        )
    elif kind == "browser_qa":
        data["routes"][0]["screenshot"]["path"] = "../escape"
    elif kind == "review":
        data.update(
            verdict="changes", must_fix=[dict(task_key="TASK-1", file="../escape", problem="Bug", fix="Fix")]
        )
    elif kind == "design_check":
        data["screenshots"][0]["path"] = "../escape"
    elif kind == "prototype":
        data["changes"][0]["path"] = "../escape"
    elif kind == "repro":
        data["file"] = "../escape"
    elif kind == "context_pack":
        data["symbols"] = {"../escape": ["run"]}
    elif kind == "handoff":
        data["changed_files"] = ["../escape"]
    else:
        # Repository/branch names and record IDs are identifiers, not filesystem paths.
        assert ARTIFACT_KINDS[kind].model_validate(data)
        return
    with pytest.raises(ValidationError):
        ARTIFACT_KINDS[kind].model_validate(data)


def test_parser_size_boundary_and_nested_duplicate_keys() -> None:
    raw = b'{"criteria":[]}'
    assert parse_artifact("acceptance", raw + b" " * (5 * 1024 * 1024 - len(raw)))
    with pytest.raises(ArtifactError, match="^duplicate_json_key$"):
        parse_artifact("tokens", b'{"used":{"a":1,"a":2},"proposed":[]}')
    with pytest.raises(ArtifactError):
        parse_artifact("acceptance", b"[" * 2000 + b"]" * 2000)


def test_nested_tokens_remain_immutable_and_round_trip() -> None:
    from aegisflow.contracts.artifacts import Tokens

    payload: dict[str, Any] = dict(
        used={"palette": {"colors": ["blue", "red"], "scale": 2}}, proposed=[], digest=SHA
    )
    model = Tokens.model_validate(payload)
    payload["used"]["palette"]["colors"].append("green")
    assert Tokens.model_validate(model.model_dump()) == model
    assert Tokens.model_validate_json(model.model_dump_json()) == model
    palette = model.used["palette"]
    assert isinstance(palette, Mapping)
    assert palette["colors"] == ("blue", "red")
    attempted_mutation: Any = palette
    with pytest.raises(TypeError):
        attempted_mutation["colors"] = ("green",)


@pytest.mark.parametrize(
    "path",
    [
        "web/src/app/requests/[requestId]/page.tsx",
        "web/src/app/(dashboard)/{draft}/page.tsx",
    ],
)
def test_nextjs_repo_paths_are_literal_paths(path: str) -> None:
    assert TypeAdapter(RepoPath).validate_python(path) == path
    model = ARTIFACT_KINDS["handoff"].model_validate(samples()["handoff"] | {"changed_files": [path]})
    assert type(model).model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize("path", ["/", "/requests/1", "/requests/[requestId]", "/requests/1/"])
def test_ui_route_accepts_absolute_url_path(path: str) -> None:
    from aegisflow.contracts.artifacts import TaskUi

    ui = TaskUi.model_validate(dict(routes=[path], states=[], new_components=[], preview_files=[]))
    assert ui.routes == (path,)
    assert TaskUi.model_validate_json(ui.model_dump_json()) == ui


@pytest.mark.parametrize(
    "path",
    [
        "",
        "requests/1",
        "//host/path",
        "/requests//1",
        "https://host/path",
        "/../x",
        "/requests/../1",
        "/requests/1..2",
        "/requests\\1",
        "/requests/\n1",
        "/requests/\x7f1",
        "/requests/1?sort=new",
        "/requests/1#details",
    ],
)
def test_ui_route_rejects_non_path_or_unsafe_path(path: str) -> None:
    from aegisflow.contracts.artifacts import TaskUi

    with pytest.raises(ValidationError):
        TaskUi.model_validate(dict(routes=[path], states=[], new_components=[], preview_files=[]))


@pytest.mark.parametrize(
    ("kind", "changes"),
    [
        ("browser_qa", {"routes": []}),
        ("design_check", {"screenshots": []}),
        ("verify", {"commands": []}),
        ("verify", {"suites": []}),
        ("verify", {"suites": [suite(executed=0, passed=0)]}),
    ],
)
def test_success_requires_something_checked(kind: str, changes: dict[str, Any]) -> None:
    cls = ARTIFACT_KINDS[kind]
    assert cls.model_validate(samples()[kind])
    with pytest.raises(ValidationError):
        cls.model_validate(samples()[kind] | changes)
    assert cls.model_validate(samples()[kind] | changes | {"passed": False})


@pytest.mark.parametrize("changes", [{"tasks": []}, {"tasks": [task(allowed_files=[])]}])
def test_plan_requires_tasks_and_allowed_files(changes: dict[str, Any]) -> None:
    assert Plan.model_validate(plan())
    with pytest.raises(ValidationError):
        Plan.model_validate(plan(**changes))


@pytest.mark.parametrize(
    ("name", "field", "payload"),
    [
        ("ContextPack", "summary", samples()["context_pack"]),
        ("Criterion", "text", criterion()),
        ("Criterion", "expected", criterion()),
        ("PlanTask", "title", task()),
        ("PlanTask", "goal", task()),
        ("MustFix", "problem", dict(task_key="TASK-1", file="main.py", problem="Bug", fix="Fix")),
        ("MustFix", "fix", dict(task_key="TASK-1", file="main.py", problem="Bug", fix="Fix")),
        ("MissingSkill", "note", dict(stack_item="Python", note="Missing skill")),
        (
            "Skill",
            "reason",
            dict(
                id="skill",
                stage=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
                reason="Useful",
                source="plan",
                cli="codex",
                sha256=SHA,
            ),
        ),
        ("ProposedToken", "why", dict(name="color", value="blue", why="Contrast")),
        ("FollowUp", "title", dict(title="Improve docs", why="Clarity")),
        ("FollowUp", "why", dict(title="Improve docs", why="Clarity")),
        ("StackSignal", "evidence", dict(source="main.py", evidence="Python")),
        ("Proposal", "change", dict(target="rules", change="Pin evidence")),
        ("Lesson", "text", dict(text="Pin evidence", scope="project", evidence=["verify"])),
        (
            "ManualCheck",
            "observation",
            dict(authorized_actor="owner", observation="Inspect layout", receipt_scope="head"),
        ),
        ("Repro", "failure_signature", samples()["repro"]),
        ("Repro", "command", samples()["repro"]),
        ("VerifyCommand", "cmd", verify()["commands"][0]),
        ("HardcodedValue", "value", dict(file="main.py", line=1, value="red")),
        ("AxeFinding", "target", dict(rule="contrast", impact="serious", target="button")),
    ],
)
def test_artifact_free_text_preserves_whitespace(name: str, field: str, payload: dict[str, Any]) -> None:
    from aegisflow.contracts import artifacts

    cls: type[Contract] = getattr(artifacts, name)
    text = "  Observation\nwith details.\n"
    model = cls.model_validate(payload | {field: text})
    assert getattr(model, field) == text
    assert cls.model_validate_json(model.model_dump_json()) == model
    for blank in ("", " \t\r\n"):
        with pytest.raises(ValidationError):
            cls.model_validate(payload | {field: blank})


@pytest.mark.parametrize(
    ("name", "field", "payload"),
    [
        ("Handoff", "decisions", samples()["handoff"]),
        ("Handoff", "open_questions", samples()["handoff"]),
        ("Lesson", "evidence", dict(text="Lesson", scope="project", evidence=["verify"])),
        ("DesignCheck", "console_errors", samples()["design_check"] | {"passed": False}),
        ("BrowserRoute", "console_errors", samples()["browser_qa"]["routes"][0]),
        ("BrowserRoute", "request_errors", samples()["browser_qa"]["routes"][0]),
    ],
)
def test_free_text_sequences_preserve_whitespace(name: str, field: str, payload: dict[str, Any]) -> None:
    from aegisflow.contracts import artifacts

    cls: type[Contract] = getattr(artifacts, name)
    text = "  Observation\n"
    model = cls.model_validate(payload | {field: [text]})
    assert getattr(model, field) == (text,)
    assert cls.model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        cls.model_validate(payload | {field: [" \n"]})


@pytest.mark.parametrize(
    ("name", "field", "payload"),
    [
        ("VerifyCommand", "duration_s", verify()["commands"][0]),
        ("VisualDiff", "ratio", samples()["browser_qa"]["visual_diff"][0]),
        (
            "MetricCheck",
            "threshold",
            dict(
                unit="ms",
                comparator="<=",
                threshold=1,
                measurement_scope="request",
                sample="fixture",
                environment="offline",
            ),
        ),
    ],
)
@pytest.mark.parametrize("value", ["0.5", True, False])
def test_artifact_floats_are_strict(name: str, field: str, payload: dict[str, Any], value: Any) -> None:
    from aegisflow.contracts import artifacts

    cls: type[Contract] = getattr(artifacts, name)
    for valid in (0, 0.5):
        model = cls.model_validate(payload | {field: valid})
        assert cls.model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        cls.model_validate(payload | {field: value})


def test_planned_test_commands_preserve_newlines() -> None:
    text = "pytest backend/tests -q\n"
    model = Plan.model_validate(plan(tasks=[task(tests=[text])]))
    assert model.tasks[0].tests == (text,)
    assert Plan.model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        Plan.model_validate(plan(tasks=[task(tests=[" \n"])]))


def test_context_commands_preserve_newlines() -> None:
    data = samples()["context_pack"] | {"commands": {"test": "pytest\n"}}
    model = ARTIFACT_KINDS["context_pack"].model_validate(data)
    assert model.model_dump()["commands"]["test"] == "pytest\n"
    assert type(model).model_validate_json(model.model_dump_json()) == model
    with pytest.raises(ValidationError):
        ARTIFACT_KINDS["context_pack"].model_validate(data | {"commands": {"test": " \n"}})


@pytest.mark.parametrize("note", ["", "Checked\n"])
def test_optional_notes_may_be_empty(note: str) -> None:
    qa = samples()["browser_qa"]
    qa["criteria"][0]["note"] = note
    assert ARTIFACT_KINDS["browser_qa"].model_validate(qa).model_dump()["criteria"][0]["note"] == note
    security = ARTIFACT_KINDS["security"].model_validate(samples()["security"] | {"llm_notes": note})
    assert security.model_dump()["llm_notes"] == note


def test_design_check_baseline_digest_optional_and_validated() -> None:
    data = samples()["design_check"]
    parsed = DesignCheck.model_validate(data)
    assert parsed.baseline_digest is None
    parsed = DesignCheck.model_validate(data | {"baseline_digest": SHA})
    assert parsed.baseline_digest == SHA
    with pytest.raises(ValidationError):
        DesignCheck.model_validate(data | {"baseline_digest": "invalid"})


def test_plan_outside_library_is_optional_and_preserves_old_digest():
    old = Plan.model_validate(plan())
    empty = Plan.model_validate(plan(outside_library=[]))
    assert old.outside_library == ()
    assert "outside_library" not in empty.model_dump(mode="json")
    assert digest_of(old) == digest_of(empty)
    entry = {"name": "example", "ecosystem": "npm", "purpose": "parse", "reason": "needed"}
    populated = Plan.model_validate(plan(outside_library=[entry]))
    assert populated.outside_library[0].name == "example"
    assert digest_of(populated) != digest_of(old)


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "x" * 201),
        ("purpose", "x" * 501),
        ("reason", "x" * 1001),
        ("reason", " \n"),
        ("ecosystem", "other"),
    ],
)
def test_plan_outside_library_bounds(field, value):
    entry = {"name": "example", "ecosystem": "npm", "purpose": "parse", "reason": "needed"}
    entry[field] = value
    with pytest.raises(ValidationError):
        Plan.model_validate(plan(outside_library=[entry]))


def test_plan_outside_library_count_and_worker_marker():
    entry = {"name": "example", "ecosystem": "npm", "purpose": "parse", "reason": "needed"}
    assert len(Plan.model_validate(plan(outside_library=[entry] * 20)).outside_library) == 20
    with pytest.raises(ValidationError):
        Plan.model_validate(plan(outside_library=[entry] * 21))
    old = Plan.model_validate(plan())
    assert "package_policy" not in old.model_dump(mode="json")
    assert old.package_policy is None


def test_legacy_plan_design_fields_do_not_change_digest():
    old = Plan.model_validate(plan())
    restored = Plan.model_validate_json(old.model_dump_json())
    explicit = Plan.model_validate(plan(design_digest=None, uncovered=[], tasks=[task(design_refs=[])]))
    assert restored == old
    assert digest_of(explicit) == digest_of(old)
    assert "design_digest" not in old.model_dump(mode="json")
    assert "uncovered" not in old.model_dump(mode="json")
    assert "design_refs" not in old.model_dump(mode="json")["tasks"][0]
