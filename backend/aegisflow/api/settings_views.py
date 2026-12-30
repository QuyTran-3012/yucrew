"""Cấu hình công khai cho chủ sở hữu."""

import math
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, ValidationError
from sqlalchemy import JSON, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, check_version, lock_key, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor, password_required
from aegisflow.api.views import View
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.effective_settings import active_knowledge, effective, knowledge_for
from aegisflow.manager.settings import ManagerFix
from aegisflow.manager.settings import read as read_manager_fix
from aegisflow.settings import Settings
from aegisflow.usage.policy_rows import active_policy

router = APIRouter()
DISCLOSED_FIELDS = {
    "execution",
    "github",
    "merge",
    "dependencies",
    "language",
    "previews",
    "preview_install_id",
    "bootstrap",
    "knowledge",
    "timezone",
    "claude_model_cheap",
    "claude_model_strong",
    "codex_model_cheap",
    "codex_model_strong",
    "claude_path",
    "codex_path",
    "codex_account",
    "gitleaks_path",
    "semgrep_venv",
    "browser_chrome",
    "browser_node",
    "browser_playwright",
    "browser_axe",
    "browser_fonts",
    "key_file",
    "project_day_tokens",
    "global_day_tokens",
}
WITHHELD_FIELDS = {
    "database_url",
    "data_dir",
    "console_origin",
    "bind_host",
    "bind_port",
    "claude_account",
    "skill_roots",
    "library",
    "library_tools",
}


class SettingDetail(View):
    value: str | int | bool | ManagerFix | None
    source: Literal["default", "environment", "owner"]
    changeable: bool
    reason: str | None
    default: str | int | bool | ManagerFix | None
    changeAt: str | None = None


class SettingsView(View):
    managerFix: ManagerFix = Field(default_factory=ManagerFix)
    settingDetails: dict[str, SettingDetail] = Field(default_factory=dict)
    execution: str
    github: str
    merge: bool
    dependencies: bool
    previews: bool
    bootstrap: bool
    knowledge: bool
    knowledgeReason: str | None = None
    timezone: str
    claudeModelCheap: str
    claudeModelStrong: str
    codexModelCheap: str | None
    codexModelStrong: str | None
    secondCliConfigured: bool
    claudeConfigured: bool
    codexConfigured: bool
    gitleaksConfigured: bool
    semgrepConfigured: bool
    browserConfigured: bool
    keyConfigured: bool
    projectDayTokens: int
    globalDayTokens: int


@router.get("/api/v1/settings")
def settings(http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> SettingsView:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    with http.app.state.engine.connect() as conn:
        s = effective(conn, http.app.state.settings)
        certified = active_knowledge(conn, http.app.state.settings, http.app.state.agent_bundle)
        policy = active_policy(conn, http.app.state.budget_policy, None)
        overrides = set(conn.scalars(select(t.safe_setting.c.key)))
        budget_owner = (
            conn.scalar(select(t.budget_policy.c.id).where(t.budget_policy.c.project_id.is_(None)).limit(1))
            is not None
        )
        details = _details(s, http.app.state.settings, overrides, certified, policy, budget_owner)
        manager_fix = read_manager_fix(conn)
        details["manager_fix"] = _manager_detail(manager_fix, "manager_fix" in overrides)
    knowledge = knowledge_for(s, certified)
    return SettingsView(
        settingDetails=details,
        managerFix=manager_fix,
        execution=s.execution,
        github=s.github,
        merge=s.merge == "on",
        dependencies=s.dependencies == "on",
        previews=s.previews == "on",
        bootstrap=s.bootstrap == "on",
        knowledge=knowledge == "on",
        knowledgeReason="locked_by_version" if certified == "off" else None,
        timezone=s.timezone,
        claudeModelCheap=s.claude_model_cheap,
        claudeModelStrong=s.claude_model_strong,
        codexModelCheap=s.codex_model_cheap,
        codexModelStrong=s.codex_model_strong,
        secondCliConfigured=s.codex_path is not None,
        claudeConfigured=s.claude_path is not None,
        codexConfigured=s.codex_path is not None,
        gitleaksConfigured=s.gitleaks_path is not None,
        semgrepConfigured=s.semgrep_venv is not None,
        browserConfigured=s.browser_tools() is not None,
        keyConfigured=s.key_file is not None,
        projectDayTokens=s.project_day_tokens,
        globalDayTokens=policy.global_day_tokens,
    )


_KEYS = frozenset(("timezone", "language", "dependencies", "knowledge", "previews", "manager_fix"))
_ACTION = "settings.changed"


class SettingBody(Contract):
    value: Any
    revision: Annotated[int, Field(strict=True, ge=0)]


class ResetBody(Contract):
    revision: Annotated[int, Field(strict=True, ge=0)]


class SettingView(SettingDetail):
    revision: int


def _manager_detail(value: ManagerFix, overridden: bool) -> SettingDetail:
    return SettingDetail(
        value=value,
        source="owner" if overridden else "default",
        changeable=True,
        reason=None,
        default=ManagerFix(),
    )


def _details(current, base, overrides, certified, policy, budget_owner):
    result = {}
    for key in ("timezone", "language", "dependencies", "knowledge", "previews"):
        source = "owner" if key in overrides else "environment" if key in base.model_fields_set else "default"
        reason = (
            "locked_by_version"
            if key == "knowledge" and certified == "off"
            else "not_configured"
            if key == "previews" and base.preview_install_id is None
            else None
        )
        value = knowledge_for(current, certified) if key == "knowledge" else getattr(current, key)
        result[key] = SettingDetail(
            value=value,
            source=source,
            changeable=reason is None,
            reason=reason,
            default=Settings.model_fields[key].default,
        )
    for name, field in (
        ("execution", "execution"),
        ("github", "github"),
        ("merge", "merge"),
        ("bootstrap", "bootstrap"),
        ("claudeModelCheap", "claude_model_cheap"),
        ("claudeModelStrong", "claude_model_strong"),
        ("codexModelCheap", "codex_model_cheap"),
        ("codexModelStrong", "codex_model_strong"),
    ):
        source = "environment" if field in base.model_fields_set else "default"
        result[name] = SettingDetail(
            value=getattr(current, field),
            source=source,
            changeable=False,
            reason="read_only",
            default=Settings.model_fields[field].default,
        )
    for name, field, value, owner in (
        ("projectDayTokens", "project_day_tokens", policy.project_day_tokens, False),
        ("globalDayTokens", "global_day_tokens", policy.global_day_tokens, budget_owner),
    ):
        source = "owner" if owner else "environment" if field in base.model_fields_set else "default"
        result[name] = SettingDetail(
            value=value,
            source=source,
            changeable=True,
            reason=None,
            default=Settings.model_fields[field].default,
            changeAt="/api/v1/projects/{project_id}/budget-policy"
            if name == "projectDayTokens"
            else "/api/v1/budget-policy",
        )
    return result


def _ensure_key(key: str) -> None:
    if key not in _KEYS:
        raise ApiError(404, "not_found", "Not found")


def _revision(conn, key: str) -> int:
    row = conn.execute(
        select(t.audit_log.c.detail)
        .where(t.audit_log.c.action == _ACTION, t.audit_log.c.detail["key"].astext == key)
        .order_by(t.audit_log.c.id.desc())
        .limit(1)
    ).first()
    revision = int(row.detail["revision"]) if row else 0
    if key == "password_login":
        stored = conn.scalar(select(t.safe_setting.c.revision).where(t.safe_setting.c.key == key))
        revision = max(revision, stored or 0)
    return revision


class PasswordLoginView(Contract):
    required: bool
    revision: int


class PasswordLoginBody(Contract):
    required: Annotated[bool, Field(strict=True)]
    revision: Annotated[int, Field(strict=True, ge=0)]
    password: str | None = Field(default=None, max_length=1024, repr=False)


class _PasswordLoginCommand(Contract):
    required: bool
    revision: int


@router.get("/api/v1/password-login", response_model=PasswordLoginView)
def password_login_get(
    http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> PasswordLoginView:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    with http.app.state.engine.connect() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock_shared(:lock)"),
            {"lock": lock_key("settings", "", "setting", "password_login")},
        )
        revision = _revision(conn, "password_login")
        required = password_required(conn)
    response.headers["ETag"] = etag_of("setting:password_login", revision)
    return PasswordLoginView(required=required, revision=revision)


@router.post("/api/v1/password-login")
def password_login_change(
    body: PasswordLoginBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    from aegisflow.api.commands import _NAME, _fingerprint, _json, _render
    from aegisflow.api.errors import error_response

    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    ctx = _context(None, http, actor)
    if not _NAME.fullmatch(ctx.idempotency_key):
        raise ApiError(422, "invalid_idempotency_key", "Idempotency-Key is missing or not valid")
    safe_body = _PasswordLoginCommand(required=body.required, revision=body.revision)
    fingerprint = _fingerprint("setting:password_login", safe_body, ctx.if_match)
    with ctx.engine.begin() as conn:
        if not body.required:
            if body.password is None:
                raise ApiError(422, "invalid_request", "The request is not valid")
            result = ctx.sessions.verify_password(conn, body.password)
            if isinstance(result, timedelta):
                error = ApiError(429, "login_throttled", "Too many failed attempts, try again later")
                return error_response(
                    error, ctx.trace_id, {"Retry-After": str(max(1, math.ceil(result.total_seconds())))}
                )
            if result == "wrong":
                return error_response(ApiError(401, "invalid_credentials", "Wrong password"), ctx.trace_id)
        if not ctx.sessions.hold(conn, ctx.token):
            raise ApiError(401, "unauthorized", "Sign in to continue")
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"),
            {"lock": lock_key(actor.id, "", "safe-settings", ctx.idempotency_key)},
        )
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"),
            {"lock": lock_key("settings", "", "setting", "password_login")},
        )
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.action == _ACTION,
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.detail["command_key"].astext == ctx.idempotency_key,
            )
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        ).first()
        if saved:
            outcome = (
                Recorded({"revision": saved.detail["revision"]})
                if saved.detail["fingerprint"] == fingerprint
                else Conflict("idempotency_conflict")
            )
            return _json(*_render(ctx, outcome))
        revision = _revision(conn, "password_login")
        failure = check_version(
            "setting:password_login", body.revision, if_match=ctx.if_match, seen_revision=revision
        )
        if failure:
            return _json(*_render(ctx, failure))
        old = password_required(conn)
        stmt = pg_insert(t.safe_setting).values(
            key="password_login",
            value={"required": body.required},
            revision=revision + 1,
            changed_by=actor.id,
            changed_at=func.clock_timestamp(),
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[t.safe_setting.c.key],
                set_={
                    "value": stmt.excluded.value,
                    "revision": stmt.excluded.revision,
                    "changed_by": stmt.excluded.changed_by,
                    "changed_at": stmt.excluded.changed_at,
                },
            )
        )
        if body.required:
            conn.execute(
                update(t.session)
                .where(t.session.c.passwordless.is_(True), t.session.c.revoked_at.is_(None))
                .values(revoked_at=ctx.sessions.clock())
            )
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action=_ACTION,
                at=func.clock_timestamp(),
                detail={
                    "key": "password_login",
                    "revision": revision + 1,
                    "old": old,
                    "new": body.required,
                    "command_key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                },
            )
        )
        return _json(*_render(ctx, Recorded({"revision": revision + 1})))


@router.get("/api/v1/settings/{key}")
def setting(
    key: str, http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> SettingView:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    _ensure_key(key)
    with http.app.state.engine.connect() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock_shared(:lock)"),
            {"lock": lock_key("settings", "", "setting", key)},
        )
        revision = _revision(conn, key)
        current = effective(conn, http.app.state.settings)
        certified = active_knowledge(conn, http.app.state.settings, http.app.state.agent_bundle)
        override = conn.scalar(select(t.safe_setting.c.key).where(t.safe_setting.c.key == key))
        detail = _details(
            current,
            http.app.state.settings,
            {key} if override else set(),
            certified,
            http.app.state.budget_policy,
            False,
        )
        if key == "manager_fix":
            detail[key] = _manager_detail(read_manager_fix(conn), bool(override))
        selected = detail[key]
    response.headers["ETag"] = etag_of(f"setting:{key}", revision)
    return SettingView(**selected.model_dump(), revision=revision)


def _change(key: str, body: SettingBody | ResetBody, http: Request, actor: Actor, reset: bool) -> Response:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    _ensure_key(key)
    if not reset:
        assert isinstance(body, SettingBody)
        from aegisflow.usage.policy import BudgetPolicy

        value = body.value
        valid = (
            key == "language"
            and (value is None or type(value) is str and value in ("vi", "en"))
            or key in ("dependencies", "knowledge", "previews")
            and type(value) is str
            and value in ("on", "off")
            or key == "timezone"
            and type(value) is str
        )
        if key == "manager_fix":
            try:
                ManagerFix.model_validate(value)
                valid = True
            except ValidationError:
                valid = False
        if valid and key == "timezone" and isinstance(value, str):
            try:
                BudgetPolicy(timezone=value)
            except ValueError:
                valid = False
        if not valid:
            raise ApiError(422, "invalid_setting", f"Invalid value for {key}")
    ctx = _context(None, http, actor)
    from aegisflow.api.commands import _fingerprint

    fingerprint = _fingerprint(f"setting:{key}", body, ctx.if_match)

    def replay(conn):
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.action == _ACTION,
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.detail["command_key"].astext == ctx.idempotency_key,
            )
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        ).first()
        if saved is None:
            return None
        if saved.detail["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        return Recorded({"revision": saved.detail["revision"]})

    def handle(conn):
        if key == "timezone":
            from aegisflow.usage.policy_rows import policy_lock

            policy_lock(conn, exclusive=True)
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock_key("settings", "", "setting", key)}
        )
        revision = _revision(conn, key)
        if failure := check_version(
            f"setting:{key}", body.revision, if_match=ctx.if_match, seen_revision=revision
        ):
            return failure
        old = conn.execute(
            select(t.safe_setting.c.value).where(t.safe_setting.c.key == key)
        ).scalar_one_or_none()
        value = body.value if isinstance(body, SettingBody) else None
        if reset:
            conn.execute(delete(t.safe_setting).where(t.safe_setting.c.key == key))
        else:
            stmt = pg_insert(t.safe_setting).values(
                key=key,
                value=JSON.NULL if value is None else value,
                revision=revision + 1,
                changed_by=actor.id,
                changed_at=func.clock_timestamp(),
            )
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=[t.safe_setting.c.key],
                    set_={
                        "value": stmt.excluded.value,
                        "revision": stmt.excluded.revision,
                        "changed_by": stmt.excluded.changed_by,
                        "changed_at": stmt.excluded.changed_at,
                    },
                )
            )
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action=_ACTION,
                at=func.clock_timestamp(),
                detail={
                    "key": key,
                    "revision": revision + 1,
                    "old": old,
                    "new": value,
                    "command_key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                },
            )
        )
        return Recorded({"revision": revision + 1})

    return run_command(ctx, "safe-settings", f"setting:{key}", body, handle, replay=replay)


@router.put("/api/v1/settings/{key}")
@router.post("/api/v1/settings/{key}")
def change_setting(
    key: str, body: SettingBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _change(key, body, http, actor, False)


@router.post("/api/v1/settings/{key}/default")
def reset_setting(
    key: str, body: ResetBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _change(key, body, http, actor, True)
