from itertools import product

import pytest

from aegisflow.orchestration.transitions import (
    StaleRevision,
    State,
    TransitionRejected,
    advance,
)

EXPECTED = {
    "request": {
        ("planning", "pause"): "paused",
        ("planning", "block"): "blocked",
        ("planning", "fail"): "failed",
        ("planning", "cancel"): "cancelled",
        ("planning", "submit"): "planning",
        ("planning", "open_gate"): "waiting_approval",
        ("waiting_approval", "pause"): "paused",
        ("waiting_approval", "block"): "blocked",
        ("waiting_approval", "fail"): "failed",
        ("waiting_approval", "cancel"): "cancelled",
        ("waiting_approval", "approve_plan"): "running",
        ("waiting_approval", "approve_design"): "running",
        ("waiting_approval", "change_plan"): "planning",
        ("waiting_approval", "change_design"): "running",
        ("running", "pause"): "paused",
        ("running", "block"): "blocked",
        ("running", "fail"): "failed",
        ("running", "cancel"): "cancelled",
        ("running", "open_gate"): "waiting_approval",
        ("running", "open_pr"): "pr_open",
        ("running", "retry"): "running",
        ("pr_open", "pause"): "paused",
        ("pr_open", "block"): "blocked",
        ("pr_open", "fail"): "failed",
        ("pr_open", "cancel"): "cancelled",
        ("pr_open", "retry"): "running",
        ("pr_open", "approve_pr"): "pr_open",
        ("pr_open", "merge"): "merged",
        ("pr_open", "change_pr"): "running",
        ("paused", "block"): "blocked",
        ("paused", "fail"): "failed",
        ("paused", "cancel"): "cancelled",
        ("paused", "resume_planning"): "planning",
        ("paused", "resume_waiting_approval"): "waiting_approval",
        ("paused", "resume_running"): "running",
        ("paused", "resume_pr_open"): "pr_open",
        ("paused", "resume_blocked"): "blocked",
        ("paused", "resume_failed"): "failed",
        ("blocked", "pause"): "paused",
        ("blocked", "fail"): "failed",
        ("blocked", "cancel"): "cancelled",
        ("blocked", "resume_planning"): "planning",
        ("blocked", "resume_waiting_approval"): "waiting_approval",
        ("blocked", "resume_running"): "running",
        ("blocked", "resume_pr_open"): "pr_open",
        ("blocked", "resume_paused"): "paused",
        ("blocked", "resume_failed"): "failed",
        ("blocked", "retry"): "running",
        ("blocked", "retry_planning"): "planning",
        ("failed", "pause"): "paused",
        ("failed", "block"): "blocked",
        ("failed", "cancel"): "cancelled",
        ("failed", "retry"): "running",
        ("failed", "retry_planning"): "planning",
    },
    "task": {
        **{
            (status, "replan"): "planned"
            for status in ("queued", "running", "completed", "paused", "blocked", "failed", "cancelled")
        },
        ("planned", "queue"): "queued",
        ("planned", "cancel"): "cancelled",
        ("queued", "start"): "running",
        ("queued", "block"): "blocked",
        ("queued", "fail"): "failed",
        ("queued", "pause"): "paused",
        ("queued", "cancel"): "cancelled",
        ("running", "complete"): "completed",
        ("running", "block"): "blocked",
        ("running", "fail"): "failed",
        ("running", "pause"): "paused",
        ("running", "cancel"): "cancelled",
        ("completed", "requeue"): "queued",
        ("completed", "supersede"): "cancelled",
        ("failed", "requeue"): "queued",
        ("failed", "cancel"): "cancelled",
        ("blocked", "requeue"): "queued",
        ("blocked", "cancel"): "cancelled",
        ("paused", "resume"): "queued",
        ("paused", "cancel"): "cancelled",
    },
    "stage_run": {
        ("queued", "claim"): "running",
        ("queued", "open_gate"): "waiting_approval",
        ("queued", "skip"): "skipped",
        ("queued", "cancel"): "cancelled",
        ("running", "succeed"): "succeeded",
        ("running", "fail"): "failed",
        ("running", "requeue"): "queued",
        ("running", "cancel"): "cancelled",
        ("waiting_approval", "approve"): "succeeded",
        ("waiting_approval", "reject"): "failed",
        ("waiting_approval", "cancel"): "cancelled",
    },
    "attempt": {
        ("active", "end"): "ended",
        ("active", "revoke"): "revoked",
    },
}


ENTITIES = {
    "request": (
        "planning",
        "waiting_approval",
        "running",
        "pr_open",
        "merged",
        "paused",
        "blocked",
        "failed",
        "cancelled",
    ),
    "task": ("planned", "queued", "running", "completed", "paused", "blocked", "failed", "cancelled"),
    "stage_run": ("queued", "running", "waiting_approval", "succeeded", "failed", "skipped", "cancelled"),
    "attempt": ("active", "ended", "revoked"),
}
COMMANDS = {entity: {command for _, command in table} | {"", "unknown"} for entity, table in EXPECTED.items()}


@pytest.mark.parametrize("entity", EXPECTED)
def test_every_transition_pair(entity):
    for (status, command), target in EXPECTED[entity].items():
        result = advance(State(entity=entity, status=status, revision=4), command, 4)
        assert (result.status, result.revision, result.event) == (target, 5, f"{entity}.{command}")

    for status, command in product(ENTITIES[entity], COMMANDS[entity]):
        if (status, command) not in EXPECTED[entity]:
            with pytest.raises(TransitionRejected):
                advance(State(entity=entity, status=status, revision=4), command, 4)


def test_approve_after_cancel_is_rejected():
    with pytest.raises(TransitionRejected):
        advance(State(entity="stage_run", status="cancelled", revision=1), "approve", 1)


def test_wrong_revision_is_stale():
    with pytest.raises(StaleRevision):
        advance(State(entity="task", status="queued", revision=3), "start", 2)


def test_api_request_table_is_the_same():
    from aegisflow.api.transitions import TRANSITIONS

    actual = {(str(status), action): str(target) for (status, action), target in TRANSITIONS.items()}
    assert actual == EXPECTED["request"]
