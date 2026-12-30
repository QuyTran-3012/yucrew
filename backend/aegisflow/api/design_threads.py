"""Góp ý của chủ sở hữu gắn với đối tượng của thiết kế."""

from datetime import datetime
from functools import partial
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import Connection, exists, insert, select, update
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Recorded,
    Stale,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import lock_row, missing, record, valid_text
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import DesignCheck, Prototype, Tokens
from aegisflow.contracts.base import Contract, Id, Revision, Sha256
from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.design.comments import CommentPlace, DesignObjects, objects_from_artifacts, rebase_comments

TargetKind = Literal["component", "token", "screen", "node"]
_TargetId = Annotated[str, Field(strict=True, min_length=1, max_length=2000)]
_Body = Annotated[str, Field(strict=True, min_length=1, max_length=4000)]


class OpenDesignThreadBody(Contract):
    targetKind: TargetKind
    targetId: _TargetId
    body: _Body = Field(repr=False)
    digest: Sha256


class CloseDesignThreadBody(Contract):
    revision: Revision
    reason: _Body = Field(repr=False)


class DesignThreadView(Contract):
    id: Id
    targetKind: TargetKind
    targetId: str
    openedDigest: Sha256
    body: str = Field(repr=False)
    createdAt: datetime
    status: Literal["open", "closed"]
    closedAt: datetime | None
    closeReason: str | None = Field(repr=False)
    revision: Revision
    etag: str
    place: CommentPlace


def _rows(conn: Connection, project_id: str, request_id: str, kinds: tuple[str, ...]) -> list:
    """Artifact có nội dung của các lượt không lỗi, theo thứ tự chạy; gồm cả lượt đã bị thay."""
    return list(
        conn.execute(
            select(t.artifact, t.stage_run.c.seq.label("run_seq"), t.stage_run.c.reason.label("run_reason"))
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.artifact.c.project_id)
                & (t.stage_run.c.id == t.artifact.c.stage_run_id),
            )
            .where(
                t.artifact.c.project_id == project_id,
                t.artifact.c.request_id == request_id,
                t.artifact.c.kind.in_(kinds),
                t.artifact.c.content.is_not(None),
                t.stage_run.c.status != "failed",
            )
            .order_by(t.stage_run.c.seq, t.artifact.c.created_at, t.artifact.c.id)
        )
    )


_MODELS = {"prototype": Prototype, "tokens": Tokens, "design_check": DesignCheck}


def _objects_at(rows: list, digest: str) -> DesignObjects | None:
    """Đối tượng của một phiên bản: bản mới nhất của từng loại tính tới lượt kiểm mang digest đó."""
    check = next((row for row in rows if row.kind == "design_check" and row.sha256 == digest), None)
    if check is None:
        return None
    newest = {row.kind: row for row in rows if row.run_seq <= check.run_seq}
    try:
        return objects_from_artifacts(
            [_MODELS[kind].model_validate(row.content) for kind, row in newest.items()]
        )
    except (TypeError, ValueError):
        return None


def _newest(rows: list):
    """Lượt kiểm còn hiệu lực gần nhất, cùng luật với digest của cửa Design."""
    valid = [row for row in rows if row.kind == "design_check" and row.run_reason != "superseded"]
    return valid[-1] if valid else None


def _place(old: DesignObjects | None, new: DesignObjects | None, thread) -> CommentPlace:
    if old is None or new is None:
        return CommentPlace(threadId=thread.id, state="check")
    return rebase_comments(old, new, (thread,)).places[0]


def open_thread(
    conn: Connection,
    body: OpenDesignThreadBody,
    *,
    actor: Actor,
    project_id: str,
    request_id: str,
    now: datetime,
) -> Outcome:
    current = lock_row(conn, t.request, project_id, id=request_id)
    if not body.body.strip() or not valid_text(body.body) or "\x00" in body.targetId:
        return Blocked(("invalid_comment",))
    rows = _rows(conn, project_id, request_id, tuple(_MODELS))
    newest = _newest(rows)
    if newest is None or newest.sha256 != body.digest:
        return Stale(current.revision)
    objects = _objects_at(rows, body.digest)
    if objects is None or not any(
        item.kind == body.targetKind and item.id == body.targetId for item in objects.items
    ):
        return Blocked(("design_target_invalid",))
    approved = conn.scalar(
        select(
            exists().where(
                t.approval.c.project_id == project_id,
                t.approval.c.request_id == request_id,
                t.approval.c.gate == GateKind.DESIGN,
                t.approval.c.decision == "approved",
                t.approval.c.digest == body.digest,
            )
        )
    )
    if approved:
        return Blocked(("not_applicable",))
    thread_id = uuid4().hex
    conn.execute(
        insert(t.design_thread).values(
            project_id=project_id,
            id=thread_id,
            request_id=request_id,
            target_kind=body.targetKind,
            target_id=body.targetId,
            opened_digest=body.digest,
            body=body.body,
            created_by=actor.id,
            created_at=now,
            status="open",
        )
    )
    record(
        conn,
        project_id,
        actor,
        "design_thread.opened",
        "design-thread.updated",
        f"{thread_id}:open",
        {"request_id": request_id, "thread_id": thread_id, "code": "opened"},
        now,
    )
    return Recorded({"threadId": thread_id, "revision": 1})


def close_thread(
    conn: Connection,
    thread_id: str,
    body: CloseDesignThreadBody,
    *,
    actor: Actor,
    project_id: str,
    request_id: str,
    if_match: str | None,
    now: datetime,
) -> Outcome:
    lock_row(conn, t.request, project_id, id=request_id)
    thread = lock_row(conn, t.design_thread, project_id, id=thread_id, request_id=request_id)
    failed = check_version(thread.id, thread.revision, if_match=if_match, seen_revision=body.revision)
    if failed:
        return failed
    if thread.status != "open":
        return Stale(thread.revision)
    if not body.reason.strip():
        return Blocked(("reason_required",))
    if not valid_text(body.reason):
        return Blocked(("invalid_comment",))
    conn.execute(
        update(t.design_thread)
        .where(t.design_thread.c.project_id == project_id, t.design_thread.c.id == thread_id)
        .values(
            status="closed",
            closed_by=actor.id,
            closed_at=now,
            close_reason=body.reason,
            revision=t.design_thread.c.revision + 1,
        )
    )
    record(
        conn,
        project_id,
        actor,
        "design_thread.closed",
        "design-thread.updated",
        f"{thread_id}:closed",
        {"request_id": request_id, "thread_id": thread_id, "code": "closed"},
        now,
    )
    return Recorded({"threadId": thread_id, "revision": thread.revision + 1})


router = APIRouter()


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/design-threads")
def list_threads(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> tuple[DesignThreadView, ...]:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        require_project(actor, project_id, conn)
        if (
            conn.execute(
                select(t.request.c.id).where(
                    t.request.c.project_id == project_id, t.request.c.id == request_id
                )
            ).first()
            is None
        ):
            raise missing()
        rows = _rows(conn, project_id, request_id, tuple(_MODELS))
        newest = _newest(rows)
        latest = _objects_at(rows, newest.sha256) if newest else None
        threads = conn.execute(
            select(t.design_thread)
            .where(t.design_thread.c.project_id == project_id, t.design_thread.c.request_id == request_id)
            .order_by(t.design_thread.c.created_at, t.design_thread.c.id)
        ).all()
        opened = {digest: _objects_at(rows, digest) for digest in {row.opened_digest for row in threads}}
        return tuple(
            DesignThreadView(
                id=row.id,
                targetKind=row.target_kind,
                targetId=row.target_id,
                openedDigest=row.opened_digest,
                body=row.body,
                createdAt=row.created_at,
                status=row.status,
                closedAt=row.closed_at,
                closeReason=row.close_reason,
                revision=row.revision,
                etag=etag_of(row.id, row.revision),
                place=_place(opened[row.opened_digest], latest, row),
            )
            for row in threads
        )


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/design-threads")
def create_thread(
    request_id: str,
    body: OpenDesignThreadBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    handler = partial(
        open_thread,
        body=body,
        actor=ctx.actor,
        project_id=ctx.project_id,
        request_id=request_id,
        now=ctx.sessions.clock(),
    )
    return run_command(ctx, "design-thread-open", f"requests/{request_id}/design-threads", body, handler)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/design-threads/{thread_id}/close")
def close_design_thread(
    request_id: str,
    thread_id: str,
    body: CloseDesignThreadBody,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    handler = partial(
        close_thread,
        thread_id=thread_id,
        body=body,
        actor=ctx.actor,
        project_id=ctx.project_id,
        request_id=request_id,
        if_match=ctx.if_match,
        now=ctx.sessions.clock(),
    )
    return run_command(
        ctx,
        "design-thread-close",
        f"requests/{request_id}/design-threads/{thread_id}/close",
        body,
        handler,
    )
