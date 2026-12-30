"""Bảng chuyển trạng thái dùng chung cho engine điều phối."""

from types import MappingProxyType
from typing import Literal

from aegisflow.contracts.base import Contract, Revision
from aegisflow.contracts.entities import RequestStatus as Status

Entity = Literal["request", "task", "stage_run", "attempt"]


class State(Contract):
    entity: Entity
    status: str
    revision: Revision


class Transition(Contract):
    status: str
    revision: Revision
    event: str


class StaleRevision(ValueError):
    """Revision đã không còn là revision hiện tại."""


class TransitionRejected(ValueError):
    """Cặp trạng thái và lệnh không có trong bảng."""


_OPEN = (
    Status.PLANNING,
    Status.WAITING_APPROVAL,
    Status.RUNNING,
    Status.PR_OPEN,
    Status.PAUSED,
    Status.BLOCKED,
    Status.FAILED,
)
_STOPS = {"pause": Status.PAUSED, "block": Status.BLOCKED, "fail": Status.FAILED}

REQUEST_TRANSITIONS = MappingProxyType(
    {(status, action): to for action, to in _STOPS.items() for status in _OPEN if status != to}
    | {(status, "cancel"): Status.CANCELLED for status in _OPEN}
    | {
        (stopped, f"resume_{status}"): status
        for stopped in (Status.PAUSED, Status.BLOCKED)
        for status in _OPEN
        if status != stopped
    }
    | {
        (status, "retry"): Status.RUNNING
        for status in (Status.RUNNING, Status.PR_OPEN, Status.BLOCKED, Status.FAILED)
    }
    | {(status, "retry_planning"): Status.PLANNING for status in (Status.FAILED, Status.BLOCKED)}
    | {
        (Status.PLANNING, "submit"): Status.PLANNING,
        (Status.PLANNING, "open_gate"): Status.WAITING_APPROVAL,
        (Status.RUNNING, "open_gate"): Status.WAITING_APPROVAL,
        (Status.RUNNING, "open_pr"): Status.PR_OPEN,
        (Status.PR_OPEN, "approve_pr"): Status.PR_OPEN,
        (Status.PR_OPEN, "merge"): Status.MERGED,
        (Status.WAITING_APPROVAL, "approve_plan"): Status.RUNNING,
        (Status.WAITING_APPROVAL, "approve_design"): Status.RUNNING,
        (Status.WAITING_APPROVAL, "change_plan"): Status.PLANNING,
        (Status.WAITING_APPROVAL, "change_design"): Status.RUNNING,
        (Status.PR_OPEN, "change_pr"): Status.RUNNING,
    }
)

TRANSITIONS = MappingProxyType(
    {("request", status, command): target for (status, command), target in REQUEST_TRANSITIONS.items()}
    | {
        ("task", status, "replan"): "planned"
        for status in ("queued", "running", "completed", "paused", "blocked", "failed", "cancelled")
    }
    | {
        ("task", "planned", "queue"): "queued",
        ("task", "queued", "start"): "running",
        ("task", "running", "complete"): "completed",
        ("task", "completed", "requeue"): "queued",
        ("task", "completed", "supersede"): "cancelled",
        ("task", "failed", "requeue"): "queued",
        ("task", "blocked", "requeue"): "queued",
        ("task", "queued", "block"): "blocked",
        ("task", "running", "block"): "blocked",
        ("task", "queued", "fail"): "failed",
        ("task", "running", "fail"): "failed",
        ("task", "queued", "pause"): "paused",
        ("task", "running", "pause"): "paused",
        ("task", "paused", "resume"): "queued",
        ("task", "planned", "cancel"): "cancelled",
        ("task", "queued", "cancel"): "cancelled",
        ("task", "running", "cancel"): "cancelled",
        ("task", "paused", "cancel"): "cancelled",
        ("task", "blocked", "cancel"): "cancelled",
        ("task", "failed", "cancel"): "cancelled",
        ("stage_run", "queued", "claim"): "running",
        ("stage_run", "running", "succeed"): "succeeded",
        ("stage_run", "running", "fail"): "failed",
        ("stage_run", "running", "requeue"): "queued",
        ("stage_run", "queued", "open_gate"): "waiting_approval",
        ("stage_run", "waiting_approval", "approve"): "succeeded",
        ("stage_run", "waiting_approval", "reject"): "failed",
        ("stage_run", "queued", "skip"): "skipped",
        ("stage_run", "queued", "cancel"): "cancelled",
        ("stage_run", "running", "cancel"): "cancelled",
        ("stage_run", "waiting_approval", "cancel"): "cancelled",
        ("attempt", "active", "end"): "ended",
        ("attempt", "active", "revoke"): "revoked",
    }
)


def advance(state: State, command: str, expected_revision: int) -> Transition:
    """Áp dụng một lệnh nếu revision và bảng đều cho phép."""
    if state.revision != expected_revision:
        raise StaleRevision("state revision is stale")
    try:
        status = TRANSITIONS[state.entity, state.status, command]
    except KeyError:
        raise TransitionRejected("transition is not allowed") from None
    return Transition(status=str(status), revision=state.revision + 1, event=f"{state.entity}.{command}")


def next_request_status(current: Status, action: str) -> Status:
    """Trạng thái request sau lệnh; ValueError nếu bảng không cho phép."""
    try:
        return REQUEST_TRANSITIONS[current, action]
    except KeyError:
        raise ValueError("transition not allowed") from None
