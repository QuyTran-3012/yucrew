import pytest
from pydantic import ValidationError

from aegisflow.contracts.entities import (
    Approval,
    ApprovalCarryover,
    Attempt,
    ErrorKind,
    GateKind,
    RequestStatus,
    Scope,
    StageRun,
    StageRunStatus,
    TaskStatus,
)


def make_approval(**changes):
    values = dict(
        project_id="p",
        request_id="r",
        gate_run_id="g",
        gate="pr",
        target_id="t",
        revision=1,
        digest="a" * 64,
        decision="approved",
        actor_id="u",
        repo="o/r",
        pr_number=1,
        target_branch="main",
        base_sha="a" * 40,
        head_sha="b" * 40,
        evidence_digest="c" * 64,
    )
    values.update(changes)
    return Approval.model_validate(values)


def make_carryover(**changes):
    values = dict(
        approval_id="a",
        gate="plan",
        from_base_sha="a" * 40,
        to_base_sha="b" * 40,
        changed_paths=("src/a.ts",),
        rule_version="1",
        overlap=(),
        patch_applies=True,
        refactor_ui=False,
    )
    values.update(changes)
    return ApprovalCarryover.model_validate(values)


def test_tree_digest_is_not_a_git_sha():
    with pytest.raises(ValidationError):
        make_approval(gate="pr", head_sha="a" * 64)


@pytest.mark.parametrize(
    "field", ["repo", "pr_number", "target_branch", "base_sha", "head_sha", "evidence_digest"]
)
def test_pr_approval_requires_reviewed_target(field):
    with pytest.raises(ValidationError):
        make_approval(gate="pr", **{field: None})


@pytest.mark.parametrize(
    "change",
    [
        {"gate": "pr"},
        {"overlap": ["src/a.ts"]},
        {"changed_paths": None},
        {"patch_applies": False},
        {"refactor_ui": True},
    ],
)
def test_carryover_rejected(change):
    with pytest.raises(ValidationError):
        make_carryover(**change)


def test_enum_values():
    assert {x.value for x in RequestStatus} == set(
        "planning waiting_approval running pr_open merged paused blocked failed cancelled".split()
    )
    assert {x.value for x in TaskStatus} == set(
        "planned queued running completed paused blocked failed cancelled".split()
    )
    assert {x.value for x in StageRunStatus} == set(
        "queued running waiting_approval succeeded failed skipped cancelled".split()
    )
    assert {x.value for x in Scope} == {"task", "request"}
    assert {x.value for x in GateKind} == {"plan", "design", "pr"}
    assert {x.value for x in ErrorKind} == set(
        (
            "quota auth timeout crash test_fail no_change budget artifact_invalid sandbox_violation "
            "scope_violation review_changes design_check_fail qa_fail design_drift preview_unavailable "
            "environment_missing "
            "security_blocked stale_revision reconciliation_required"
        ).split()
    )


def test_approval_other_gates_and_decision():
    fields = dict(
        repo=None, pr_number=None, target_branch=None, base_sha=None, head_sha=None, evidence_digest=None
    )
    assert make_approval(gate="plan", **fields).gate == "plan"
    for gate in ("plan", "design"):
        for field in fields:
            with pytest.raises(ValidationError):
                make_approval(gate=gate, **(fields | {field: getattr(make_approval(), field)}))
    with pytest.raises(ValidationError):
        make_approval(decision="pending")
    with pytest.raises(ValidationError):
        make_approval(revision=0)


def test_stage_scope_and_id():
    values = dict(
        stage_run_id="s",
        project_id="p",
        request_id="r",
        stage_id="custom_stage",
        scope="task",
        task_id="t",
        revision=1,
        status="queued",
    )
    assert StageRun.model_validate(values).task_id == "t"
    for change in (
        {"task_id": None},
        {"scope": "request"},
        {"stage_id": "bad-id"},
        {"stage_id": ""},
        {"revision": 0},
    ):
        with pytest.raises(ValidationError):
            StageRun.model_validate(values | change)
    assert StageRun.model_validate(values | {"scope": "request", "task_id": None})


def test_attempt_constraints():
    values = dict(attempt_id="a", stage_run_id="s", generation=0, policy_epoch=0, cli="x", model="m")
    assert Attempt.model_validate(values).lease_expires_at is None
    for change in ({"generation": -1}, {"policy_epoch": -1}, {"lease_expires_at": "2020-01-01T00:00:00"}):
        with pytest.raises(ValidationError):
            Attempt.model_validate(values | change)
