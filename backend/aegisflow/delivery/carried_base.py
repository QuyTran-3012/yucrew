"""Đọc chuỗi base còn hiệu lực của plan đã duyệt."""

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Connection

from aegisflow.contracts.entities import ApprovalCarryover
from aegisflow.db import tables as t
from aegisflow.manager.plan_approval import approved_plan


def carried_bases(conn: Connection, project_id: str, request_id: str) -> tuple[str, ...]:
    accepted = approved_plan(conn, project_id, request_id)
    if accepted is None:
        return ()
    approval = accepted.approval
    rows = conn.execute(
        select(t.approval_carryover.c.seq, t.approval_carryover.c.payload)
        .where(
            t.approval_carryover.c.project_id == project_id,
            t.approval_carryover.c.approval_id == approval.id,
        )
        .order_by(t.approval_carryover.c.seq)
    ).all()
    request_base = conn.scalar(
        select(t.request.c.base_sha).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
    )
    if request_base is None:
        return ()
    links = []
    for seq, payload in rows:
        try:
            link = ApprovalCarryover.model_validate(payload)
        except (ValidationError, TypeError):
            links.append((seq, None))
            continue
        links.append((seq, link if link.approval_id == approval.id and link.gate == "plan" else None))
    result: list[str] = []
    cursor = request_base
    seen = {cursor}
    before_seq: int | None = None
    while True:
        matches = [
            (seq, link)
            for seq, link in links
            if (before_seq is None or seq < before_seq) and link is not None and link.to_base_sha == cursor
        ]
        if len(matches) != 1:
            break
        seq, link = matches[0]
        if any(
            bad_seq > seq and (before_seq is None or bad_seq < before_seq) and bad_link is None
            for bad_seq, bad_link in links
        ):
            break
        if link.from_base_sha in seen:
            break
        result.append(link.from_base_sha)
        seen.add(link.from_base_sha)
        cursor = link.from_base_sha
        before_seq = seq
    return tuple(result)
