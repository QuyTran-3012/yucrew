"""Quan sát điều kiện của PR và ghi thay đổi."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from sqlalchemy import Connection, insert, select

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.protection import merge_blockers
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.events import append_event

CODES = ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch")


class Observation(Contract):
    checks: dict[str, bool]
    reasons: tuple[str, ...]
    pull_state: Literal["open", "closed", "merged", "unknown"]
    base_tip: str | None


def observe(
    github: GitHubClient, transport: Transport, clone: Path, *, operation, head_sha: str, base_sha: str
) -> Observation:
    receipt = operation.receipt
    remote = Remote(owner=receipt["owner"], name=receipt["name"])
    info = github.repository(remote)
    if info.id != receipt["github_repo_id"]:
        return Observation(
            checks=dict.fromkeys(CODES, False),
            reasons=("repository_changed",),
            pull_state="unknown",
            base_tip=None,
        )
    pull = github.get_pull(remote, receipt["number"])
    protection = github.protection(remote, receipt["base_branch"])
    states = github.check_states(remote, head_sha)
    ref = f"refs/heads/{receipt['base_branch']}"
    tip = transport.ls_remote(clone, remote, (ref,)).get(ref)
    if tip is None:
        raise TransportFailed("remote_invalid")
    blockers = merge_blockers(protection, states, pull, head_sha=head_sha, base_branch=receipt["base_branch"])
    reasons = tuple(dict.fromkeys(reason.split(":", 1)[0] for reason in blockers))
    if tip != base_sha:
        reasons += ("base_moved",)
    structural = ("protection_", "merge_queue_unsupported", "branch_not_strict")
    checks = {
        "required_suites": bool(protection.required)
        and all(states.get(name) == "success" for name in protection.required),
        "branch_up_to_date": tip == base_sha,
        "match_head_commit": pull.state == "open"
        and not pull.merged
        and pull.head_sha == head_sha
        and pull.base_ref == receipt["base_branch"],
        "protected_branch": not any(reason.startswith(structural) for reason in blockers),
    }
    return Observation(
        checks=checks,
        reasons=reasons,
        pull_state="merged" if pull.merged else "open" if pull.state == "open" else "closed",
        base_tip=tip,
    )


def record_observation(
    conn: Connection,
    *,
    project_id: str,
    request_id: str,
    head_sha: str,
    observation: Observation,
    at: datetime,
) -> bool:
    request = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).first()
    if request is None or request.status != "pr_open" or request.head_sha != head_sha:
        return False
    rows = conn.execute(
        select(t.pr_check.c.code, t.pr_check.c.passed, t.pr_check.c.created_at)
        .where(
            t.pr_check.c.project_id == project_id,
            t.pr_check.c.request_id == request_id,
            t.pr_check.c.head_sha == head_sha,
        )
        .order_by(t.pr_check.c.created_at, t.pr_check.c.id)
    ).all()
    previous = {row.code: row.passed for row in rows}
    if rows and at <= rows[-1].created_at:
        at = rows[-1].created_at + timedelta(microseconds=1)
    event = conn.execute(
        select(t.event.c.payload)
        .where(
            t.event.c.project_id == project_id,
            t.event.c.type == "delivery.checks_changed",
            t.event.c.payload["requestId"].astext == request_id,
            t.event.c.payload["headSha"].astext == head_sha,
        )
        .order_by(t.event.c.stream_seq.desc())
        .limit(1)
    ).scalar_one_or_none()
    changed = False
    for code in CODES:
        value = observation.checks[code]
        if previous.get(code) != value:
            conn.execute(
                insert(t.pr_check).values(
                    project_id=project_id,
                    id=uuid4().hex,
                    request_id=request_id,
                    revision=request.revision,
                    head_sha=head_sha,
                    code=code,
                    passed=value,
                    created_at=at,
                )
            )
            changed = True
    if changed or event is None or event.get("reasons") != list(observation.reasons):
        append_event(
            conn,
            project_id,
            "delivery.checks_changed",
            {
                "requestId": request_id,
                "headSha": head_sha,
                "checks": observation.checks,
                "reasons": list(observation.reasons),
                "at": at.isoformat(),
            },
            actor_id=None,
        )
        return True
    return False
