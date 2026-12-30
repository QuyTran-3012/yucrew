from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest

from aegisflow.contracts.artifacts import ARTIFACT_KINDS, Acceptance, Plan, digest_of, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.execution.adapter import AdapterStopped, StageArtifact, StageInput
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from aegisflow.orchestration.registry import RequestFlags, load_registry

REGISTRY = load_registry(Path.cwd())


def stage_input(**changes):
    return StageInput.model_validate(
        dict(
            project_id="project",
            request_id="request",
            request_key="REQ-1",
            title="Title",
            description=None,
            workflow="small-change",
            touches_ui=False,
            touches_backend=True,
            stage_id="context_pack",
            task_key=None,
            run_id="run",
            attempt_id="attempt",
            generation=1,
            plan_version=1,
            base_sha="a" * 40,
            head_sha="a" * 40,
            snapshot_id="snapshot",
            artifacts={},
        )
        | changes
    )


@pytest.mark.parametrize(
    "workflow,ui",
    [(w, ui) for w in sorted(REGISTRY.workflows) for ui in (False, True) if w != "ui-feature" or ui],
)
@pytest.mark.parametrize("two_tasks", [False, True])
def test_all_workflow_outputs(tmp_path, workflow, ui, two_tasks):
    tasks: dict[str, tuple[str, ...]] = {"TASK-1": ()}
    if two_tasks:
        tasks["TASK-2"] = ("TASK-1",)
    flags = RequestFlags(touches_ui=ui, touches_backend=not ui, has_approved_baseline=False)
    steps = REGISTRY.expand(workflow, flags, tasks)
    adapter = FakeAdapter(REGISTRY, tasks=tasks)
    artifacts = {}
    head = "a" * 40
    for index, step in enumerate(steps):
        stage = REGISTRY.stages[step.stage_id]
        if step.skipped or stage.kind == "gate":
            continue
        value = stage_input(
            workflow=workflow,
            touches_ui=ui,
            touches_backend=not ui,
            stage_id=step.stage_id,
            task_key=step.task_key,
            run_id=f"run-{index}",
            head_sha=head,
            artifacts=artifacts,
        )
        first = tmp_path / f"{index}-a"
        second = tmp_path / f"{index}-b"
        first.mkdir()
        second.mkdir()
        result = adapter.run(value, first, lambda: False)
        again = adapter.run(value, second, lambda: False)
        names = adapter_outputs(stage, workflow)
        assert {p.name for p in first.iterdir()} == {file_name(name) for name in names}
        assert {p.name for p in second.iterdir()} == {file_name(name) for name in names}
        assert result == again
        if names & {"diff", "patch"}:
            assert result.head_sha and len(result.head_sha) == 40
            int(result.head_sha, 16)
            head = result.head_sha
        else:
            assert result.head_sha is None
        for name in names:
            raw = (first / file_name(name)).read_bytes()
            assert raw == (second / file_name(name)).read_bytes()
            if name in ARTIFACT_KINDS:
                parsed: Any = parse_artifact(name, raw)
                if name == "plan":
                    assert isinstance(parsed, Plan)
                    assert {t.key: t.depends_on for t in parsed.tasks} == tasks
                    assert parsed.digest == digest_of(parsed, {"digest"})
                    acceptance_raw = (
                        (first / file_name("acceptance")).read_bytes()
                        if "acceptance" in names
                        else artifacts["acceptance"].content
                    )
                    acceptance = Acceptance.model_validate_json(acceptance_raw)
                    assert {c.id for c in acceptance.criteria} <= {
                        c for t in parsed.tasks for c in t.criteria
                    }
                elif name == "review":
                    assert parsed.verdict == "approve" and not parsed.must_fix
                elif name == "security":
                    assert parsed.passed and not any(f.status == "open" for f in parsed.findings)
                elif name == "verify":
                    assert parsed.passed and any(s.executed and s.passed for s in parsed.suites)
                    assert any(c.exit_code == 0 for c in parsed.commands)
                elif name == "browser_qa":
                    assert parsed.passed
                elif name == "pr":
                    assert parsed.head_sha == head and parsed.base_sha == value.base_sha
                    assert parsed.evidence_digest == artifacts["evidence"].sha256
            artifacts[name] = StageArtifact(id=name, sha256=sha256(raw).hexdigest(), content=raw)
        if "review" in names:
            raw = b"sealed evidence"
            artifacts["evidence"] = StageArtifact(id="evidence", sha256=sha256(raw).hexdigest(), content=raw)


def test_script_and_stop(tmp_path):
    stage_id = next(k for k, s in REGISTRY.stages.items() if len(adapter_outputs(s, "feature")) > 1)
    value = stage_input(workflow="feature", stage_id=stage_id)
    adapter = FakeAdapter(REGISTRY, script={(stage_id, None, 1): ErrorKind.TIMEOUT})
    assert adapter.run(value, tmp_path, lambda: False).error_kind == ErrorKind.TIMEOUT
    assert not tuple(tmp_path.iterdir())
    calls = iter([False, True])
    with pytest.raises(AdapterStopped):
        adapter.run(value, tmp_path, lambda: next(calls))
    assert len(tuple(tmp_path.iterdir())) == 1


def test_head_depends_on_run_and_generation(tmp_path):
    stage_id = next(k for k, stage in REGISTRY.stages.items() if "diff" in adapter_outputs(stage, "feature"))
    adapter = FakeAdapter(REGISTRY)
    value = stage_input(workflow="feature", stage_id=stage_id, task_key="TASK-1")
    heads = set()
    for index, current in enumerate(
        (value, value.model_copy(update={"run_id": "other"}), value.model_copy(update={"generation": 2}))
    ):
        directory = tmp_path / str(index)
        directory.mkdir()
        result = adapter.run(current, directory, lambda: False)
        heads.add(result.head_sha)
        if (directory / file_name("verify")).exists():
            assert (
                cast(Any, parse_artifact("verify", (directory / file_name("verify")).read_bytes())).head_sha
                == result.head_sha
            )
    assert len(heads) == 3
    assert None not in heads


@pytest.mark.parametrize("kind", ["verify", "design_check", "browser_qa", "review", "security"])
def test_scripted_report_writes_valid_failed_report(tmp_path, kind):
    from aegisflow.orchestration.outputs import verdict

    stage_id, stage = next(
        (key, s) for key, s in REGISTRY.stages.items() if kind in adapter_outputs(s, "feature")
    )
    row = stage_input(
        workflow="feature", stage_id=stage_id, task_key="TASK-1" if stage.scope == "task" else None
    )
    adapter = FakeAdapter(REGISTRY, tasks={"TASK-1": ()}, script={(stage_id, row.task_key, 1): "report"})
    result = adapter.run(row, tmp_path, lambda: False)
    parsed = parse_artifact(kind, (tmp_path / file_name(kind)).read_bytes())
    assert result.error_kind is None
    assert verdict({kind: parsed.model_dump(mode="json")}) is not None


def test_stage_input_feedback_defaults_to_empty_and_is_immutable():
    row = stage_input()
    assert dict(row.feedback) == {}
    with pytest.raises(TypeError):
        cast(dict[str, StageArtifact], row.feedback)["verify"] = StageArtifact(
            id="report", sha256="a" * 64, content=b"report"
        )
