"""Lệnh owner cho tài khoản; chỉ worker mở hộp nhận và ghi file."""

import hashlib
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict, Field, SecretStr
from pydantic.alias_generators import to_camel
from sqlalchemy import func, insert, select, update

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    PreconditionRequired,
    Recorded,
    Stale,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, Flag, Revision, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.quota_wait import try_now
from aegisflow.orchestration.selector import running_account_counts
from aegisflow.runtime import accounts as a

router = APIRouter()
RELOAD = "/api/v1/accounts"


def owner(actor: Annotated[Actor, Depends(writer)]) -> Actor:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    return actor


Owner = Annotated[Actor, Depends(owner)]


class DraftFields(a.AccountForm):
    model_config = ConfigDict(alias_generator=to_camel)
    account_id: str | None = None
    purpose: Literal["save", "check", "models"] = "save"

    def form(self) -> a.AccountForm:
        return a.AccountForm(**{k: getattr(self, k) for k in a.AccountForm.model_fields})


class AccountDraftBody(DraftFields):
    credential: SecretStr | None = None


class RevisionBody(Contract):
    revision: Revision


class SaveBody(RevisionBody):
    fingerprint: str


class ModelsBody(RevisionBody):
    pass


class AllowModelBody(RevisionBody):
    model: Annotated[str, Field(min_length=1, max_length=200)]
    allowed: Flag


class EnabledBody(RevisionBody):
    enabled: Flag


class ParallelBody(RevisionBody):
    maxParallel: Annotated[int, Field(strict=True, ge=1, le=4)]


class CliBody(RevisionBody):
    autoSwitch: Flag


class OrderItem(RevisionBody):
    id: str


class OrderBody(Contract):
    cli: str
    order: tuple[OrderItem, ...]


class EmptyBody(Contract):
    pass


_EMPTY_BODY = EmptyBody()


class FormView(Contract):
    model_config = ConfigDict(alias_generator=to_camel)
    provider: Literal["anthropic", "openai"]
    kind: Literal["api_key", "setup_token", "chatgpt", "claude_login"]
    label: str
    custom_origin: str | None = None
    api_path: str | None = None
    auth_style: Literal["x_api_key", "bearer"] | None = None
    models: tuple[str, ...] = ()


class AccountModelView(Contract):
    model: str
    status: str
    allowed: bool
    reasonCode: str | None
    source: str | None
    checkedAt: datetime | None


class ModelJobView(Contract):
    kind: Literal["list", "check"]
    state: Literal["pending", "checking"]


class ManagedAccountView(Contract):
    kind: Literal["api_key", "setup_token", "chatgpt", "claude_login"] | None
    label: str
    customOrigin: str | None
    apiPath: str | None
    authStyle: str | None
    id: str
    enabled: bool
    position: int
    revision: int
    etag: str
    busy: bool
    maxParallel: int
    runningCount: int
    state: Literal["off", "needs_signin", "quota", "rate_limited", "active"]
    needsSigninCode: str | None
    quotaResetAt: datetime | None
    nextTryAt: datetime | None
    rateLimitedUntil: datetime | None
    createdAt: datetime
    lastRunAt: datetime | None
    models: tuple[AccountModelView, ...]
    modelJob: ModelJobView | None


class CliView(Contract):
    cli: Literal["claude", "codex"]
    autoSwitch: bool
    revision: int
    etag: str
    accounts: tuple[ManagedAccountView, ...]


class AccountsView(Contract):
    boxReady: bool
    claudePasteEnabled: bool
    clis: tuple[CliView, ...]


class CheckModel(Contract):
    model: str
    status: str
    checkedAt: datetime | None = None


class CheckResult(Contract):
    lines: tuple[str, ...]
    models: tuple[CheckModel, ...]


class DraftView(Contract):
    id: str
    accountId: str | None
    purpose: Literal["save", "check", "models"]
    form: FormView
    state: str
    revision: int
    fingerprint: str
    resultCode: str | None
    result: CheckResult | None
    expiresAt: datetime
    saveState: Literal["saving", "saved", "failed"] | None
    savedAccountId: str | None


class RecordedDraft(Contract):
    kind: Literal["recorded"]
    value: DraftView


def account_error(error: a.AccountError, revision: int = 1, reload_url: str = RELOAD):
    code = error.code
    if code == "not_found":
        raise ApiError(404, code, "Not found") from None
    if code == "box_unavailable":
        raise ApiError(503, code, "Credential box is unavailable") from None
    if code == "revision_conflict":
        return Stale(revision, reload_url)
    if code in (
        "account_busy",
        "check_invalid",
        "draft_closed",
        "credential_changed",
        "idempotency_conflict",
        "signin_busy",
        "signin_closed",
        "code_not_requested",
    ):
        return Conflict(code)
    if code in (
        "form_invalid",
        "address",
        "key_invalid",
        "cli_invalid",
        "code_invalid",
        "method_invalid",
        "method_off",
    ):
        return Blocked((code,))
    raise AssertionError("Unknown account error code") from None


def _draft_error(conn, actor, identity, error):
    revision = a.read_draft(conn, actor.id, identity)["revision"] if error.code == "revision_conflict" else 1
    return account_error(error, revision)


def audit_account(conn, actor, action, detail):
    conn.execute(insert(t.audit_log).values(actor_id=actor.id, action="account." + action, detail=detail))


def _draft(conn, actor, identity):
    row = a.read_draft(conn, actor.id, identity)
    intent = conn.execute(select(a.INTENT).where(a.INTENT.c.draft_id == identity)).mappings().one_or_none()
    return {
        "id": row["id"],
        "accountId": row["account_id"],
        "purpose": row["purpose"],
        "form": {to_camel(k): v for k, v in row["form"].items()},
        "state": row["state"],
        "revision": row["revision"],
        "fingerprint": row["fingerprint"],
        "resultCode": row["result_code"],
        "result": None
        if row["result"] is None
        else {
            "lines": row["result"]["lines"],
            "models": [{to_camel(k): v for k, v in m.items()} for m in row["result"]["models"]],
        },
        "expiresAt": row["expires_at"].isoformat(),
        "saveState": None
        if intent is None
        else {"intended": "saving", "file_written": "saving", "confirmed": "saved", "failed": "failed"}[
            intent["state"]
        ],
        "savedAccountId": intent["account_id"] if intent else None,
    }


@router.get("/api/v1/accounts", response_model=AccountsView)
def list_accounts(http: Request, actor: Owner):
    with http.app.state.engine.connect() as conn:
        rows = (
            conn.execute(
                select(a.ACCOUNT)
                .where((a.ACCOUNT.c.status == "active") | (a.ACCOUNT.c.kind == "setup_token"))
                .order_by(a.ACCOUNT.c.position, a.ACCOUNT.c.id)
            )
            .mappings()
            .all()
        )
        settings = {r.cli: r for r in conn.execute(select(t.runtime_cli_settings))}
        reasons = {}
        jobs = conn.execute(
            select(a.DRAFT.c.account_id, a.DRAFT.c.result_code, a.DRAFT.c.result)
            .where(
                a.DRAFT.c.purpose == "models",
                a.DRAFT.c.result.is_not(None),
                a.DRAFT.c.state.in_(("checked", "failed")),
            )
            .order_by(a.DRAFT.c.created_at.desc(), a.DRAFT.c.id.desc())
        )
        for job in jobs:
            for model in job.result.get("models", []):
                if model["status"] != "not_checked" or job.result_code not in (None, "ok", "account_changed"):
                    reasons.setdefault(
                        (job.account_id, model["model"]), None if job.result_code == "ok" else job.result_code
                    )
        active_jobs = {}
        for job in conn.execute(
            select(a.DRAFT.c.account_id, a.DRAFT.c.purpose, a.DRAFT.c.state, a.DRAFT.c.result)
            .where(
                a.DRAFT.c.purpose.in_(("check", "models")),
                a.DRAFT.c.state.in_(("pending", "checking")),
                a.DRAFT.c.expires_at > func.clock_timestamp(),
            )
            .order_by(a.DRAFT.c.created_at, a.DRAFT.c.id)
        ):
            active_jobs.setdefault(
                job.account_id,
                {
                    "kind": "list" if job.purpose == "models" and job.result is None else "check",
                    "state": job.state,
                },
            )
        models = defaultdict(list)
        for r in conn.execute(select(t.runtime_account_model).order_by(t.runtime_account_model.c.model)):
            models[r.account_id].append(
                dict(
                    model=r.model,
                    status=r.status,
                    allowed=r.allowed,
                    reasonCode=None if r.allowed else reasons.get((r.account_id, r.model)),
                    source=r.source,
                    checkedAt=r.checked_at,
                )
            )
        running = dict(conn.execute(running_account_counts()).all())
        last = dict(
            conn.execute(
                select(t.attempt.c.account_id, func.max(t.attempt.c.started_at)).group_by(
                    t.attempt.c.account_id
                )
            ).all()
        )
        ready = conn.scalar(select(t.runtime_box_key.c.key_id)) is not None
        now = conn.scalar(select(func.clock_timestamp()))
    clis = []
    for cli, provider in a.PROVIDERS.items():
        accounts = []
        for r in rows:
            if r["provider"] != provider:
                continue
            state = (
                "needs_signin"
                if r["kind"] == "setup_token"
                else "off"
                if not r["enabled"]
                else "needs_signin"
                if r["needs_signin_at"]
                else "quota"
                if r["quota_exhausted_at"]
                else "rate_limited"
                if r["rate_limited_until"] and r["rate_limited_until"] > now
                else "active"
            )
            view = {
                to_camel(k): r[k]
                for k in (
                    "id",
                    "kind",
                    "label",
                    "custom_origin",
                    "api_path",
                    "auth_style",
                    "enabled",
                    "max_parallel",
                    "position",
                    "revision",
                    "needs_signin_code",
                    "quota_reset_at",
                    "next_try_at",
                    "rate_limited_until",
                    "created_at",
                )
            }
            accounts.append(
                view
                | dict(
                    etag=etag_of(r["id"], r["revision"]),
                    busy=running.get(r["id"], 0) > 0,
                    runningCount=running.get(r["id"], 0),
                    state=state,
                    lastRunAt=last.get(r["id"]),
                    models=models[r["id"]],
                    modelJob=active_jobs.get(r["id"]),
                )
            )
        revision = settings[cli].revision if cli in settings else 1
        clis.append(
            dict(
                cli=cli,
                autoSwitch=settings[cli].auto_switch if cli in settings else True,
                revision=revision,
                etag=etag_of(cli, revision),
                accounts=accounts,
            )
        )
    from aegisflow.runtime.account_signin import claude_paste_enabled

    return dict(boxReady=ready, claudePasteEnabled=claude_paste_enabled(), clis=clis)


@router.get("/api/v1/accounts/drafts/{identity}", response_model=DraftView)
def get_draft(identity: str, http: Request, actor: Owner):
    with http.app.state.engine.connect() as conn:
        try:
            return _draft(conn, actor, identity)
        except a.AccountError as error:
            return account_error(error)


@router.post("/api/v1/accounts/drafts", response_model=RecordedDraft, status_code=201)
def create_draft(body: AccountDraftBody, http: Request, actor: Owner):
    ctx = _context(None, http, actor)
    public = DraftFields(**body.model_dump(by_alias=True, exclude={"credential"}))
    identity = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key])).hexdigest()

    def handle(conn):
        if body.purpose == "models":
            return Blocked(("form_invalid",))
        try:
            a.create_draft(
                conn,
                actor.id,
                public.form(),
                body.credential.get_secret_value() if body.credential else None,
                account_id=body.account_id,
                purpose=body.purpose,
                identity=identity,
            )
            audit_account(
                conn, actor, "check", {"draft": identity, "account": body.account_id, "purpose": body.purpose}
            )
            return Recorded(_draft(conn, actor, identity), 201)
        except a.AccountError as error:
            return account_error(error)

    def replay(conn):
        row = (
            conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == identity, a.DRAFT.c.owner_id == actor.id))
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        try:
            same = (row["form"], row["account_id"], row["purpose"]) == (
                public.form().normalized(),
                public.account_id,
                public.purpose,
            )
        except a.AccountError:
            same = False
        # Không so key: key khác dưới cùng Idempotency-Key cố ý không thể phát hiện.
        return Recorded(_draft(conn, actor, identity), 201) if same else Conflict("idempotency_conflict")

    return run_command(ctx, "account-draft", identity, public, handle, replay=replay)


@router.post("/api/v1/accounts/drafts/{identity}/save")
def save_draft(identity: str, body: SaveBody, http: Request, actor: Owner):
    def handle(conn):
        try:
            intent = a.save_draft(conn, actor.id, identity, body.revision, body.fingerprint)
            audit_account(conn, actor, "save", {"draft": identity, "intent": intent})
            return Recorded({"intentId": intent})
        except a.AccountError as error:
            return _draft_error(conn, actor, identity, error)

    def replay(conn):
        row = (
            conn.execute(
                select(a.INTENT).where(a.INTENT.c.draft_id == identity, a.INTENT.c.owner_id == actor.id)
            )
            .mappings()
            .one_or_none()
        )
        if row and (row["draft_revision"], row["draft_fingerprint"]) == (body.revision, body.fingerprint):
            return Recorded({"intentId": row["id"]})
        return None

    return run_command(_context(None, http, actor), "account-save", identity, body, handle, replay=replay)


@router.post("/api/v1/accounts/drafts/{identity}/cancel")
def cancel_draft(identity: str, body: RevisionBody, http: Request, actor: Owner):
    def handle(conn):
        try:
            a.cancel_draft(conn, actor.id, identity, body.revision)
            audit_account(conn, actor, "check", {"draft": identity, "state": "cancelled"})
            return Recorded({"revision": body.revision + 1})
        except a.AccountError as error:
            return _draft_error(conn, actor, identity, error)

    return run_command(
        _context(None, http, actor), "account-cancel", identity, body, handle, replay=lambda _: None
    )


@router.post("/api/v1/accounts/order")
def order_accounts(body: OrderBody, http: Request, actor: Owner):
    def handle(conn):
        try:
            a.set_order(conn, body.cli, tuple((r.id, r.revision) for r in body.order))
            audit_account(conn, actor, "order", body.model_dump(mode="json"))
            return Recorded({"cli": body.cli})
        except a.AccountError as error:
            revisions = conn.scalars(
                select(a.ACCOUNT.c.revision).where(
                    a.ACCOUNT.c.provider == a.PROVIDERS.get(body.cli), a.ACCOUNT.c.status == "active"
                )
            ).all()
            return account_error(error, max(revisions, default=1))

    return run_command(
        _context(None, http, actor), "account-order", body.cli, body, handle, replay=lambda _: None
    )


def _change(identity, body, http, actor, action):
    ctx = _context(None, http, actor)
    table = t.runtime_cli_settings if action == "auto_switch" else a.ACCOUNT
    column = table.c.cli if action == "auto_switch" else table.c.id

    def handle(conn):
        row = conn.execute(select(table).where(column == identity).with_for_update()).mappings().one_or_none()
        if action == "auto_switch":
            if identity not in a.PROVIDERS:
                return Blocked(("cli_invalid",))
            revision = row["revision"] if row else 1
        elif row is None or row["status"] != "active":
            raise ApiError(404, "not_found", "Not found")
        else:
            revision = row["revision"]
        failure = check_version(identity, body.revision, if_match=ctx.if_match, seen_revision=revision)
        if isinstance(failure, Stale | PreconditionRequired):
            return replace(
                failure,
                reload_url=RELOAD,
                **({"current_revision": revision} if isinstance(failure, Stale) else {}),
            )
        try:
            if action == "enabled":
                a.set_account_enabled(conn, identity, body.revision, body.enabled)
            elif action == "parallel":
                a.set_account_parallel(conn, identity, body.revision, body.maxParallel)
            elif action == "auto_switch":
                a.set_auto_switch(conn, identity, body.revision, body.autoSwitch)
            else:
                a.revoke_row(conn, identity, body.revision, actor.id)
            if action != "remove":
                audit_account(conn, actor, action, {"id": identity} | body.model_dump())
            return Recorded({"revision": body.revision + 1})
        except a.AccountError as error:
            current = conn.scalar(select(table.c.revision).where(column == identity))
            return account_error(error, current or 1)

    return run_command(ctx, "account-" + action, identity, body, handle, replay=lambda _: None)


@router.post("/api/v1/accounts/{identity}/models", response_model=RecordedDraft, status_code=201)
def refresh_models(identity: str, body: ModelsBody, http: Request, actor: Owner):
    ctx = _context(None, http, actor)
    prefix = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key, "models"])).hexdigest()
    request_hash = hashlib.sha256(
        canonical_json([identity, body.model_dump(exclude_unset=True), ctx.if_match])
    ).hexdigest()
    draft_id = prefix + request_hash

    def replay(conn):
        row = conn.execute(
            select(a.DRAFT.c.id).where(a.DRAFT.c.owner_id == actor.id, a.DRAFT.c.id.startswith(prefix))
        ).first()
        if row is None:
            return None
        if row.id != draft_id:
            return Conflict("idempotency_conflict")
        return Recorded(_draft(conn, actor, draft_id), 201)

    def handle(conn):
        row = (
            conn.execute(select(a.ACCOUNT).where(a.ACCOUNT.c.id == identity).with_for_update())
            .mappings()
            .one_or_none()
        )
        if row is None or row["status"] != "active":
            raise ApiError(404, "not_found", "Not found")
        failure = check_version(identity, body.revision, if_match=ctx.if_match, seen_revision=row["revision"])
        if failure is not None:
            return replace(failure, reload_url=RELOAD)
        busy = conn.scalar(
            select(a.DRAFT.c.id)
            .where(
                a.DRAFT.c.account_id == identity,
                a.DRAFT.c.purpose == "models",
                a.DRAFT.c.state.in_(("pending", "checking")),
                a.DRAFT.c.expires_at > func.clock_timestamp(),
            )
            .limit(1)
        )
        if busy is not None:
            return Conflict("account_busy")
        try:
            form = a.account_form(row)
            a.create_draft(
                conn, actor.id, form, None, account_id=identity, purpose="models", identity=draft_id
            )
            audit_account(
                conn,
                actor,
                "models",
                {"id": identity, "draft": draft_id},
            )
            return Recorded(_draft(conn, actor, draft_id), 201)
        except a.AccountError as error:
            return account_error(error)

    return run_command(ctx, "account-models", identity, body, handle, replay=replay)


@router.post("/api/v1/accounts/{identity}/models/allow")
def allow_model(identity: str, body: AllowModelBody, http: Request, actor: Owner):
    raw_name = body.model.encode("utf-8")
    if mask_secrets(raw_name) != raw_name:
        raise ApiError(422, "form_invalid", "Invalid model name")
    ctx = _context(None, http, actor)

    key_hash = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key, "model-allow"])).hexdigest()
    request_hash = hashlib.sha256(canonical_json([identity, body.model_dump(), ctx.if_match])).hexdigest()

    def replay(conn):
        detail = conn.scalar(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "account.model_allow",
                t.audit_log.c.detail["key"].astext == key_hash,
            )
            .limit(1)
        )
        if detail is None:
            return None
        if detail["request"] != request_hash:
            return Conflict("idempotency_conflict")
        return Recorded(detail["response"])

    def handle(conn):
        row = (
            conn.execute(select(a.ACCOUNT).where(a.ACCOUNT.c.id == identity).with_for_update())
            .mappings()
            .one_or_none()
        )
        if row is None or row["status"] != "active":
            raise ApiError(404, "not_found", "Not found")
        failure = check_version(identity, body.revision, if_match=ctx.if_match, seen_revision=row["revision"])
        if failure is not None:
            return replace(failure, reload_url=RELOAD)
        if not body.model.isprintable():
            return Blocked(("form_invalid",))
        model = (
            conn.execute(
                select(t.runtime_account_model)
                .where(
                    t.runtime_account_model.c.account_id == identity,
                    t.runtime_account_model.c.model == body.model,
                )
                .with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        if body.allowed and (model is None or model["status"] != "available"):
            busy = conn.scalar(
                select(a.DRAFT.c.id)
                .where(
                    a.DRAFT.c.account_id == identity,
                    a.DRAFT.c.purpose.in_(("check", "models")),
                    a.DRAFT.c.state.in_(("pending", "checking")),
                    a.DRAFT.c.expires_at > func.clock_timestamp(),
                )
                .limit(1)
            )
            if busy is not None:
                return Conflict("account_busy")
            try:
                form = a.account_form(row)
                conn.execute(
                    update(a.ACCOUNT)
                    .where(a.ACCOUNT.c.id == identity)
                    .values(revision=a.ACCOUNT.c.revision + 1)
                )
                draft = a.create_draft(conn, actor.id, form, None, account_id=identity, purpose="models")
            except a.AccountError as error:
                return account_error(error)
            if model is None:
                conn.execute(
                    insert(t.runtime_account_model).values(
                        account_id=identity, model=body.model, status="not_checked", allowed=False
                    )
                )
            conn.execute(
                update(a.DRAFT)
                .where(a.DRAFT.c.id == draft["id"])
                .values(result={"lines": [], "models": [{"model": body.model, "status": "not_checked"}]})
            )
            response = {"draftId": draft["id"], "revision": row["revision"] + 1}
            audit_account(
                conn,
                actor,
                "model_allow",
                {
                    "id": identity,
                    "allowed": True,
                    "key": key_hash,
                    "request": request_hash,
                    "response": response,
                },
            )
            return Recorded(response)
        if model is None:
            return Blocked(("form_invalid",))
        conn.execute(
            update(t.runtime_account_model)
            .where(
                t.runtime_account_model.c.account_id == identity,
                t.runtime_account_model.c.model == body.model,
            )
            .values(allowed=body.allowed)
        )
        conn.execute(
            update(a.ACCOUNT).where(a.ACCOUNT.c.id == identity).values(revision=a.ACCOUNT.c.revision + 1)
        )
        response = {"revision": row["revision"] + 1}
        audit_account(
            conn,
            actor,
            "model_allow",
            {
                "id": identity,
                "allowed": body.allowed,
                "key": key_hash,
                "request": request_hash,
                "response": response,
            },
        )
        return Recorded(response)

    return run_command(ctx, "account-model-allow", identity, body, handle, replay=replay)


@router.post("/api/v1/accounts/{identity}/parallel")
def parallel(identity: str, body: ParallelBody, http: Request, actor: Owner):
    return _change(identity, body, http, actor, "parallel")


@router.post("/api/v1/accounts/{identity}/enabled")
def enabled(identity: str, body: EnabledBody, http: Request, actor: Owner):
    return _change(identity, body, http, actor, "enabled")


@router.post("/api/v1/accounts/cli/{cli}")
def auto_switch(cli: str, body: CliBody, http: Request, actor: Owner):
    return _change(cli, body, http, actor, "auto_switch")


@router.post("/api/v1/accounts/{identity}/remove")
def remove(identity: str, body: RevisionBody, http: Request, actor: Owner):
    return _change(identity, body, http, actor, "remove")


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/try-now", dependencies=[Depends(owner)])
def try_request(
    request_id: str, ctx: Annotated[CommandContext, Depends(command_context)], body: EmptyBody = _EMPTY_BODY
):
    def handle(conn):
        if not conn.scalar(
            select(t.request.c.id).where(
                t.request.c.project_id == ctx.project_id, t.request.c.id == request_id
            )
        ):
            raise ApiError(404, "not_found", "Not found")
        result = try_now(conn, ctx.project_id, request_id)
        return Recorded({"result": result}) if result == "woken" else Blocked((result,))

    return run_command(ctx, "try-now", request_id, body, handle)
