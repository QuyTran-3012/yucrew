"""Phiên đăng nhập owner; chỉ trả dữ liệu đã lọc, không giữ mã dán."""

import hashlib
from dataclasses import replace
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import SecretStr
from sqlalchemy import func, select

from aegisflow.api.accounts import RELOAD, Owner, RevisionBody, account_error, audit_account
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    Conflict,
    PreconditionRequired,
    Recorded,
    Stale,
    check_version,
    run_command,
)
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.runtime import account_signin as s
from aegisflow.runtime import accounts as a
from aegisflow.runtime.signin_pty import SigninRejected, checked_link

router = APIRouter()
BASE = RELOAD + "/signin"


class StartBody(Contract):
    cli: str
    label: str
    accountId: str | None = None
    method: Literal["device", "browser", "paste"] | None = None


class CodeBody(RevisionBody):
    code: SecretStr


class SigninView(Contract):
    id: str
    cli: Literal["claude", "codex"]
    method: Literal["device", "browser", "paste"]
    label: str
    accountId: str | None
    state: Literal["starting", "waiting", "checking", "signed_in", "expired", "failed", "cancelled"]
    resultCode: str | None
    link: str | None
    deviceCode: str | None
    codeRequested: bool
    revision: int
    etag: str
    expiresAt: datetime
    createdAt: datetime


class RecordedSignin(Contract):
    kind: Literal["recorded"]
    value: SigninView


def _started(conn, owner_id, identity):
    return conn.execute(
        select(t.audit_log.c.detail).where(
            t.audit_log.c.actor_id == owner_id,
            t.audit_log.c.action == "account.signin",
            t.audit_log.c.detail["started"].astext == identity,
        )
    ).scalar_one_or_none()


def _view(conn, row):
    expired = row["state"] in s.OPEN and row["expires_at"] <= conn.scalar(select(func.clock_timestamp()))
    state = "expired" if expired else row["state"]
    code = "expired" if expired else row["result_code"]
    link = None
    if state in s.OPEN and row["checked_link"] is not None:
        try:
            link = checked_link(row["checked_link"], row["cli"], row["method"])
        except SigninRejected:
            pass
        if link is None:
            code = "link_rejected"
    account_id = row["account_id"]
    if account_id is None and row["target_account_id"] is not None:
        original = _started(conn, row["owner_id"], row["id"])
        account_id = original["account"] if original is not None else row["target_account_id"]
    return SigninView(
        id=row["id"],
        cli=row["cli"],
        method=row["method"],
        label=row["label"],
        accountId=account_id,
        state=state,
        resultCode=code,
        link=link,
        deviceCode=row["device_code"] if state in s.OPEN else None,
        codeRequested=state == "waiting"
        and row["cli"] == "claude"
        and row["method"] != "browser"
        and row["result_code"] in ("paste_code", "code_rejected"),
        revision=row["revision"],
        etag=etag_of(row["id"], row["revision"]),
        expiresAt=row["expires_at"].isoformat(),
        createdAt=row["created_at"].isoformat(),
    ).model_dump(mode="json")


@router.post(BASE, response_model=RecordedSignin, status_code=201)
def start(body: StartBody, http: Request, actor: Owner):
    ctx = _context(None, http, actor)
    identity = hashlib.sha256(canonical_json([actor.id, "signin", ctx.idempotency_key])).hexdigest()

    def handle(conn):
        try:
            if conn.scalar(select(t.runtime_box_key.c.key_id)) is None:
                raise a.AccountError("box_unavailable")
            row = s.create_session(
                conn,
                actor.id,
                body.cli,
                body.label,
                account_id=body.accountId,
                identity=identity,
                method=body.method,
            )
            audit_account(conn, actor, "signin", {"started": identity, "account": body.accountId})
            return Recorded(_view(conn, row), 201)
        except a.AccountError as error:
            return account_error(error)

    def replay(conn):
        original = _started(conn, actor.id, identity)
        if original is None:
            return None
        row = s.read_session(conn, actor.id, identity)
        try:
            label = a.AccountForm.model_validate(
                {
                    "provider": a._provider(body.cli),
                    "kind": "chatgpt" if body.cli == "codex" else "claude_login",
                    "label": body.label,
                }
            ).normalized()["label"]
        except a.AccountError:
            return Conflict("idempotency_conflict")
        if (row["cli"], row["label"], original["account"], row["method"]) != (
            body.cli,
            label,
            body.accountId,
            body.method or ("browser" if body.cli == "claude" else "device"),
        ):
            return Conflict("idempotency_conflict")
        return Recorded(_view(conn, row), 201)

    return run_command(ctx, "account-signin", identity, body, handle, replay=replay)


@router.get(BASE + "/current", response_model=SigninView | None)
def current(http: Request, actor: Owner):
    with http.app.state.engine.connect() as conn:
        row = s.read_current_session(conn, actor.id)
        return _view(conn, row) if row is not None else None


@router.get(BASE + "/{identity}", response_model=SigninView)
def get(identity: str, http: Request, actor: Owner):
    with http.app.state.engine.connect() as conn:
        try:
            return _view(conn, s.read_session(conn, actor.id, identity))
        except a.AccountError as error:
            return account_error(error)


def _change(identity, body, http, actor, action):
    ctx = _context(None, http, actor)
    reload_url = BASE + "/" + identity

    def handle(conn):
        try:
            row = s.read_session(conn, actor.id, identity)
            conn.execute(select(s.SESSION.c.id).where(s.SESSION.c.id == identity).with_for_update())
            row = s.read_session(conn, actor.id, identity)
            failure = check_version(
                identity, body.revision, if_match=ctx.if_match, seen_revision=row["revision"]
            )
            if isinstance(failure, Stale | PreconditionRequired):
                return replace(
                    failure,
                    reload_url=reload_url,
                    **({"current_revision": row["revision"]} if isinstance(failure, Stale) else {}),
                )
            if action == "code":
                s.submit_code(conn, actor.id, identity, body.revision, body.code.get_secret_value())
            else:
                s.cancel_session(conn, actor.id, identity, body.revision)
            audit_account(conn, actor, "signin", {"codeSent" if action == "code" else "cancelled": identity})
            return Recorded(_view(conn, s.read_session(conn, actor.id, identity)))
        except a.AccountError as error:
            revision = (
                s.read_session(conn, actor.id, identity)["revision"]
                if error.code == "revision_conflict"
                else 1
            )
            return account_error(error, revision, reload_url)

    # Mã không vào dấu vân tay; phát lại gặp revision mới và nhận 412.
    return run_command(
        ctx,
        "account-signin-" + action,
        identity,
        RevisionBody(revision=body.revision),
        handle,
        replay=lambda _: None,
    )


@router.post(BASE + "/{identity}/code", response_model=RecordedSignin)
def code(identity: str, body: CodeBody, http: Request, actor: Owner):
    return _change(identity, body, http, actor, "code")


@router.post(BASE + "/{identity}/cancel", response_model=RecordedSignin)
def cancel(identity: str, body: RevisionBody, http: Request, actor: Owner):
    return _change(identity, body, http, actor, "cancel")
