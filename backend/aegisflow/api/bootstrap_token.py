"""Quản lý token GitHub dùng để tạo repository mới."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import SecretStr
from sqlalchemy import insert, select

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Recorded,
    _fingerprint,
    check_version,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract, Revision
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery import github_token
from aegisflow.effective_settings import run_values

router = APIRouter()


def _context(request: Request, actor: Actor) -> CommandContext:
    return CommandContext(
        engine=request.app.state.engine,
        sessions=request.app.state.sessions,
        token=request.state.token,
        actor=actor,
        project_id="",
        idempotency_key=request.headers.get("idempotency-key", ""),
        if_match=request.headers.get("if-match"),
        trace_id=request.state.trace_id,
        global_scope=True,
    )


class TokenBody(Contract):
    token: SecretStr
    revision: Revision


class SaveFingerprint(Contract):
    revision: Revision
    kind: Literal["bootstrap-save"] = "bootstrap-save"


class RemoveBody(Contract):
    revision: Revision


class Status(Contract):
    stored: bool
    storedAt: str | None
    checkedAt: str | None
    lastUsedAt: str | None
    result: str | None
    permissions: tuple[str, ...]
    revision: Revision
    etag: str
    draftId: str | None
    state: str | None
    draftResult: str | None


@router.get("/api/v1/bootstrap-token", response_model=Status)
def status(request: Request, actor: Annotated[Actor, Depends(require_actor)]) -> Status:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    with request.app.state.engine.connect() as conn:
        saved = (
            conn.execute(select(t.bootstrap_token).where(t.bootstrap_token.c.id == "bootstrap"))
            .mappings()
            .one_or_none()
        )
        draft = (
            conn.execute(
                select(
                    t.github_token_draft.c.id,
                    t.github_token_draft.c.state,
                    t.github_token_draft.c.result_code,
                    t.github_token_draft.c.completed_at,
                )
                .where(t.github_token_draft.c.project_id.is_(None))
                .order_by(t.github_token_draft.c.created_at.desc(), t.github_token_draft.c.id.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
    revision = saved["revision"] if saved else 1
    permissions = saved["permissions"] if saved and saved["permissions"] else {}
    return Status(
        stored=saved["stored"] if saved else False,
        storedAt=saved["stored_at"].isoformat() if saved and saved["stored_at"] else None,
        checkedAt=saved["checked_at"].isoformat()
        if saved and saved["checked_at"]
        else draft["completed_at"].isoformat()
        if draft and draft["completed_at"]
        else None,
        lastUsedAt=saved["last_used_at"].isoformat() if saved and saved["last_used_at"] else None,
        result=saved["result_code"]
        if saved and saved["result_code"]
        else draft["result_code"]
        if draft
        else None,
        permissions=tuple(permissions.get("scopes", ())),
        revision=revision,
        etag=etag_of("bootstrap-token", revision),
        draftId=draft["id"] if draft else None,
        state=draft["state"] if draft else None,
        draftResult=draft["result_code"].partition(":")[0] if draft and draft["result_code"] else None,
    )


@router.post("/api/v1/bootstrap-token", status_code=201)
def save(body: TokenBody, request: Request, actor: Annotated[Actor, Depends(writer)]):
    ctx = _context(request, actor)
    token = body.token.get_secret_value()
    if not token:
        raise ApiError(422, "invalid_input", "Invalid input")

    public = SaveFingerprint(revision=body.revision)
    fingerprint = _fingerprint("bootstrap-token", public, ctx.if_match)

    def replay(conn):
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "github.bootstrap.token.check",
                t.audit_log.c.detail["command_key"].astext == ctx.idempotency_key,
            )
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if saved is None:
            return None
        if saved["fingerprint"] != fingerprint:
            from aegisflow.api.commands import Conflict

            return Conflict("idempotency_conflict")
        return Recorded({"id": saved["draft_id"], "revision": 1, "state": "pending"}, 201)

    def handle(conn):
        current = (
            conn.execute(
                select(t.bootstrap_token).where(t.bootstrap_token.c.id == "bootstrap").with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        revision = current["revision"] if current else 1
        if stale := check_version(
            "bootstrap-token", revision, if_match=ctx.if_match, seen_revision=body.revision
        ):
            return stale
        identity = uuid4().hex
        try:
            github_token.create(
                conn, None, "bootstrap", identity, token, True, True, False, purpose="bootstrap_save"
            )
        except github_token.DraftError as error:
            return Blocked((str(error),))
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action="github.bootstrap.token.check",
                detail={
                    "command_key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "draft_id": identity,
                },
            )
        )
        return Recorded({"id": identity, "revision": 1, "state": "pending"}, 201)

    return run_command(ctx, "github-bootstrap-token-save", "bootstrap-token", public, handle, replay=replay)


@router.post("/api/v1/bootstrap-token/remove", status_code=201)
def remove(body: RemoveBody, request: Request, actor: Annotated[Actor, Depends(writer)]):
    ctx = _context(request, actor)
    fingerprint = _fingerprint("bootstrap-token-remove", body, ctx.if_match)

    def replay(conn):
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "github.bootstrap.token.remove.request",
                t.audit_log.c.detail["command_key"].astext == ctx.idempotency_key,
            )
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if saved is None:
            return None
        if saved["fingerprint"] != fingerprint:
            from aegisflow.api.commands import Conflict

            return Conflict("idempotency_conflict")
        return Recorded({"id": saved["draft_id"], "revision": 1, "state": "pending"}, 201)

    def handle(conn):
        saved = (
            conn.execute(
                select(t.bootstrap_token).where(t.bootstrap_token.c.id == "bootstrap").with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        revision = saved["revision"] if saved else 1
        if stale := check_version(
            "bootstrap-token", revision, if_match=ctx.if_match, seen_revision=body.revision
        ):
            return stale
        if run_values(conn, request.app.state.settings)["bootstrap"] == "on":
            return Blocked(("bootstrap_enabled",))
        identity = uuid4().hex
        try:
            github_token.create(
                conn, None, "bootstrap", identity, "remove", False, False, False, purpose="bootstrap_remove"
            )
        except github_token.DraftError as error:
            return Blocked((str(error),))
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action="github.bootstrap.token.remove.request",
                detail={
                    "command_key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "draft_id": identity,
                },
            )
        )
        return Recorded({"id": identity, "revision": 1, "state": "pending"}, 201)

    return run_command(
        ctx,
        "github-bootstrap-token-remove",
        "bootstrap-token-remove",
        body,
        handle,
        replay=replay,
    )
