"""Lõi của lệnh tri thức: khóa đúng hàng, kiểm precondition, đổi mã từ chối, audit và event.

Project đi qua bản ghi idempotency như mọi lệnh. Nguồn dùng chung không có project nên kết quả
được đọc lại từ audit_log. Lỗi chỉ mang mã, không bao giờ mang nội dung.
"""

import hashlib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Request, Response
from pydantic import Field
from sqlalchemy import Connection, Row, insert, select

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    CommandContext,
    Conflict,
    PreconditionRequired,
    Recorded,
    Stale,
    check_version,
    run_command,
)
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.knowledge_queries import PROJECT, SHARED
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract, Sha256, canonical_json
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.knowledge import revoke
from aegisflow.knowledge.catalog import Code, KnowledgeRefused, lock_source, lock_version, source, version

_STATUS: dict[Code, int] = {
    "missing": 404,
    "not_owner": 403,
    "stale_digest": 412,
    "stale_revision": 412,
    "not_measured": 422,
    "evaluation_not_passed": 422,
    "index_failed": 422,
    "lesson_not_shareable": 422,
}


class Seen(Contract):
    """Revision và digest người bấm đã xem. Lệnh trên nguồn dùng digest của version mới nhất."""

    revision: Annotated[int, Field(strict=True, ge=1)]
    digest: Sha256


class RevokeBody(Seen):
    reason: Literal["rights", "outdated"]  # viết thẳng: tên `Reason` đã có trong OpenAPI


type Answer = dict[str, Any] | Stale | PreconditionRequired
type Act = Callable[[Connection], Answer]


def run(
    http: Request, actor: Actor, scope: str | None, verb: str, object_id: str, body: Seen, act: Act
) -> Response:
    ctx: CommandContext = _context(scope, http, actor)
    resource = f"knowledge:{verb}:{object_id}"
    content = [resource, body.model_dump(mode="json"), ctx.if_match]
    fingerprint: str | None = None
    if scope is None:
        try:
            fingerprint = hashlib.sha256(canonical_json(content)).hexdigest()
        except UnicodeEncodeError:
            raise ApiError(422, "invalid_request", "The request is not valid") from None

    def handle(conn: Connection):
        try:
            value = act(conn)
        except KnowledgeRefused as refusal:
            status = _STATUS.get(refusal.code, 409)
            raise ApiError(status, refusal.code, "The knowledge command was refused") from None
        if not isinstance(value, dict):
            return value  # precondition
        detail = {"objectId": object_id, **value, "seenRevision": body.revision}
        if isinstance(body, RevokeBody):
            detail["reason"] = body.reason
        if scope is None:
            detail |= {"key": ctx.idempotency_key, "fingerprint": fingerprint, "value": value}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id, project_id=scope, action=f"knowledge.{verb}", detail=detail
            )
        )
        if scope is not None:
            payload = {"actor": actor.kind, "at": datetime.now(UTC).isoformat(), "objectId": object_id}
            append_event(conn, scope, f"knowledge.{verb}", payload, actor_id=actor.id)
        return Recorded(value)

    def replay(conn: Connection):
        log = t.audit_log.c
        saved = conn.scalar(
            select(log.detail).where(
                log.actor_id == actor.id,
                log.project_id.is_(None),
                log.action.startswith("knowledge."),
                log.detail["key"].as_string() == ctx.idempotency_key,
            )
        )
        if saved is None:
            return None
        if saved["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        return Recorded(saved["value"])

    # Một tên thao tác cho mọi lệnh: cùng khóa cho hai lệnh khác nhau phải thành xung đột.
    return run_command(ctx, "knowledge", resource, body, handle, replay=replay if scope is None else None)


def _require(scope: str | None, object_id: str, revision: int, body: Seen, http: Request):
    """If-Match và revision đã xem, so với hàng đã khóa."""
    reload_url = f"{PROJECT.format(project_id=scope) if scope else SHARED}/sources"
    if_match = http.headers.get("if-match")
    problem = check_version(object_id, revision, if_match=if_match, seen_revision=body.revision)
    return None if problem is None else replace(problem, reload_url=reload_url)


def version_command(
    http: Request,
    actor: Actor,
    scope: str | None,
    verb: str,
    version_id: str,
    body: Seen,
    act: Callable[[Connection, Row[Any]], dict[str, Any] | None],
    *,
    rights: bool = False,
) -> Response:
    def command(conn: Connection) -> Answer:
        if "\x00" in version_id:
            raise missing()
        source_id = conn.scalar(select(version.c.source_id).where(version.c.id == version_id))
        if source_id is None:
            raise KnowledgeRefused("missing")
        if rights:  # khóa cả họ trước mọi khóa nguồn khác
            revoke.lock_family(conn, scope, source_id, reason="rights", version_id=version_id)
        _, row = lock_version(conn, scope, version_id)
        if problem := _require(scope, version_id, row.revision, body, http):
            return problem
        if row.digest != body.digest:
            raise KnowledgeRefused("stale_digest")
        extra = act(conn, row) or {}
        revision = conn.scalar(select(version.c.revision).where(version.c.id == version_id))
        return {"sourceId": source_id, "versionId": version_id, "revision": revision} | extra

    return run(http, actor, scope, verb, version_id, body, command)


def source_command(
    http: Request,
    actor: Actor,
    scope: str | None,
    verb: str,
    source_id: str,
    body: Seen,
    act: Callable[[Connection, Row[Any], Row[Any]], dict[str, Any] | None],
    *,
    rights: bool = False,
) -> Response:
    def command(conn: Connection) -> Answer:
        if "\x00" in source_id:
            raise missing()
        if rights:
            revoke.lock_family(conn, scope, source_id, reason="rights")
        owner = lock_source(conn, scope, source_id)
        if problem := _require(scope, source_id, owner.revision, body, http):
            return problem
        newest = conn.execute(
            select(version).where(version.c.source_id == source_id).order_by(version.c.number.desc()).limit(1)
        ).one()
        if newest.digest != body.digest:
            raise KnowledgeRefused("stale_digest")
        extra = act(conn, owner, newest) or {}
        revision = conn.scalar(select(source.c.revision).where(source.c.id == source_id))
        return {"sourceId": source_id, "revision": revision} | extra

    return run(http, actor, scope, verb, source_id, body, command)
