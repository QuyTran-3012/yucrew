"""Cấu hình công khai cho chủ sở hữu."""

import math
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, StrictBool, ValidationError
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
from aegisflow.effective_settings import (
    RUN_KEYS,
    RUN_VALUES,
    active_knowledge,
    effective,
    knowledge_for,
    run_contradictions,
    run_requirements,
    run_revision,
    run_values,
)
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
    "code_map_prompt",
    "impact_check",
    "code_map_prompt_tokens",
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
    "library_content_import",
    "library_tools",
    "graph_image",
    "diagram_image",
}


class SettingRequirement(View):
    code: str
    met: bool


class SettingApplied(View):
    service: Literal["api", "worker", "preview"]
    revision: int | None
    when: datetime | None
    current: bool


class SettingChange(View):
    who: str | None
    when: datetime
    fromValue: str | None
    toValue: str | None
    revision: int


class SettingDetail(View):
    value: str | int | bool | ManagerFix | None
    source: Literal["default", "environment", "owner"]
    changeable: bool
    reason: str | None
    default: str | int | bool | ManagerFix | None
    changeAt: str | None = None
    requirements: tuple[SettingRequirement, ...] = Field(default_factory=tuple)
    applied: tuple[SettingApplied, ...] = Field(default_factory=tuple)
    changes: tuple[SettingChange, ...] = Field(default_factory=tuple)


class SettingsView(View):
    runRevision: int = Field(default_factory=int)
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
        _lock_setting(conn, "dependencies", exclusive=False)
        s = effective(conn, http.app.state.settings)
        certified = active_knowledge(conn, http.app.state.settings, http.app.state.agent_bundle)
        policy = active_policy(conn, http.app.state.budget_policy, None)
        overrides = set(conn.scalars(select(t.safe_setting.c.key)))
        budget_owner = (
            conn.scalar(select(t.budget_policy.c.id).where(t.budget_policy.c.project_id.is_(None)).limit(1))
            is not None
        )
        details = _details(s, http.app.state.settings, overrides, certified, policy, budget_owner)
        _run_details(conn, http.app.state.settings, s, details)
        revision = run_revision(conn)
        manager_fix = read_manager_fix(conn)
        details["manager_fix"] = _manager_detail(manager_fix, "manager_fix" in overrides)
    knowledge = knowledge_for(s, certified)
    return SettingsView(
        runRevision=revision,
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


_KEYS = frozenset(
    (
        "timezone",
        "language",
        "execution",
        "github",
        "merge",
        "bootstrap",
        "dependencies",
        "knowledge",
        "previews",
        "manager_fix",
        "code_map_prompt",
        "code_map_prompt_tokens",
    )
)
_ACTION = "settings.changed"


class SettingBody(Contract):
    realExecutionConfirmed: StrictBool = False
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
    for key in (
        "timezone",
        "language",
        "execution",
        "github",
        "merge",
        "bootstrap",
        "dependencies",
        "knowledge",
        "previews",
        "code_map_prompt",
        "code_map_prompt_tokens",
    ):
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
        ("impact_check", "impact_check"),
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


def _lock_setting(conn, key: str, *, exclusive: bool) -> None:
    names = ("run-settings", key) if key in RUN_KEYS else (key,)
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    for name in names:
        conn.execute(text(f"SELECT {function}(:lock)"), {"lock": lock_key("settings", "", "setting", name)})


def _run_changes_query():
    ranked = (
        select(
            t.audit_log.c.actor_id,
            t.audit_log.c.at,
            t.audit_log.c.detail,
            func.row_number()
            .over(partition_by=t.audit_log.c.detail["key"].astext, order_by=t.audit_log.c.id.desc())
            .label("position"),
            t.audit_log.c.id,
        )
        .where(t.audit_log.c.action == _ACTION, t.audit_log.c.detail["key"].astext.in_(RUN_KEYS))
        .subquery()
    )
    return (
        select(ranked.c.at, ranked.c.detail, t.actor.c.name)
        .outerjoin(t.actor, t.actor.c.id == ranked.c.actor_id)
        .where(ranked.c.position <= 10)
        .order_by(ranked.c.id.desc())
    )


def _run_details(conn, base, current, details) -> None:
    revision = run_revision(conn)
    requirements = run_requirements(conn, base, run_values(conn, base))
    receipts = {row.service: row for row in conn.execute(select(t.settings_applied))}
    applied = tuple(
        SettingApplied(
            service=service,
            revision=receipts[service].revision if service in receipts else None,
            when=receipts[service].applied_at if service in receipts else None,
            current=service in receipts
            and receipts[service].revision == revision
            and not current.run_settings_invalid,
        )
        for service in ("api", "worker", "preview")
    )
    changes = {key: [] for key in RUN_KEYS}
    for row in conn.execute(_run_changes_query()):
        detail = row.detail
        key = detail["key"]
        before = detail.get("from_value", detail.get("old"))
        after = detail.get("to_value", detail.get("new"))
        # Nếu audit cũ sai kiểu, không đưa nội dung tùy ý ra view.
        if (before is not None and before not in RUN_VALUES[key]) or (
            after is not None and after not in RUN_VALUES[key]
        ):
            continue
        changes[key].append(
            SettingChange(
                who=row.name, when=row.at, fromValue=before, toValue=after, revision=detail["revision"]
            )
        )
    for key in RUN_KEYS:
        if key in details:
            details[key] = details[key].model_copy(
                update={
                    "requirements": tuple(
                        SettingRequirement(code=code, met=met) for code, met in requirements[key]
                    ),
                    "applied": applied,
                    "changes": tuple(changes[key]),
                    "reason": "stored_settings_invalid"
                    if current.run_settings_invalid
                    else details[key].reason,
                }
            )


def _ensure_key(key: str) -> None:
    if key not in _KEYS:
        raise ApiError(404, "not_found", "Not found")


def _revision(conn, key: str) -> int:
    if key in RUN_KEYS:
        return run_revision(conn)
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
        _lock_setting(conn, key, exclusive=False)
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
        _run_details(conn, http.app.state.settings, current, detail)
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
            or key in RUN_KEYS
            and type(value) is str
            and value in RUN_VALUES[key]
            or key in ("knowledge", "previews", "code_map_prompt")
            and type(value) is str
            and value in ("on", "off")
            or key == "code_map_prompt_tokens"
            and type(value) is int
            and 1 <= value <= 1500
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
        _lock_setting(conn, key, exclusive=True)
        revision = _revision(conn, key)
        if failure := check_version(
            f"setting:{key}", body.revision, if_match=ctx.if_match, seen_revision=revision
        ):
            return failure
        old = conn.execute(
            select(t.safe_setting.c.value).where(t.safe_setting.c.key == key)
        ).scalar_one_or_none()
        value = body.value if isinstance(body, SettingBody) else None
        before = None
        after = None
        if key in RUN_KEYS:
            base = http.app.state.settings
            values = run_values(conn, base)
            before = values[key] if values[key] in RUN_VALUES[key] else None
            old = old if old in RUN_VALUES[key] else None
            next_value = getattr(base, key) if reset else value
            assert isinstance(next_value, str)
            values[key] = next_value
            after = values[key]
            if key == "execution" and before == "simulated" and after != "simulated":
                if not isinstance(body, SettingBody) or not body.realExecutionConfirmed:
                    return Conflict("real_execution_confirmation_required")
            contradictions = run_contradictions(values)
            if contradictions:
                raise ApiError(
                    409,
                    contradictions[0],
                    contradictions[0],
                    dependents=tuple(reason.split("_requires_", 1)[0] for reason in contradictions),
                    reasons=contradictions,
                )
            requirements = run_requirements(conn, base, values, lock=True)
            if values[key] == RUN_VALUES[key][1]:
                for code, met in requirements[key]:
                    if not met:
                        return Conflict(code)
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
                    **(
                        {"real_execution_confirmed": True}
                        if key == "execution" and before == "simulated" and after != "simulated"
                        else {}
                    ),
                    **({"from_value": before, "to_value": after} if key in RUN_KEYS else {}),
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
