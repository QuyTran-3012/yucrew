"""Trạng thái hướng dẫn lần đầu, suy ra từ dữ liệu vận hành hiện có."""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, StrictBool
from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, check_version, lock_key, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.api.system_health import readiness
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.effective_settings import run_values
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.usage.policy_rows import active_policy

router = APIRouter()
_STEPS = ("recovery_file", "machine", "run_mode", "coding_cli", "repository", "first_request")


class FirstRunStep(Contract):
    id: Literal["recovery_file", "machine", "run_mode", "coding_cli", "repository", "first_request"]
    state: Literal["done", "current", "waiting", "skipped"]
    reason: str | None


class FirstRunView(Contract):
    mode: Literal["trial", "real"] | None
    recoveryConfirmed: bool
    recoveryReminder: bool
    skippedSteps: tuple[int, ...]
    closed: bool
    dailyTokenLimit: int
    revision: int
    etag: str
    steps: tuple[FirstRunStep, ...]


class FirstRunBody(Contract):
    revision: Annotated[int, Field(strict=True, ge=0)]
    mode: Literal["trial", "real"] | None = None
    recoveryConfirmed: StrictBool | None = None
    skippedSteps: tuple[Annotated[int, Field(strict=True, ge=1, le=6)], ...] | None = None
    closed: StrictBool | None = None


def _saved(conn):
    row = (
        conn.execute(select(t.safe_setting).where(t.safe_setting.c.key == "first_run"))
        .mappings()
        .one_or_none()
    )
    if row is None:
        return {
            "mode": None,
            "recoveryConfirmed": False,
            "skippedSteps": (),
            "closed": False,
        }, 0
    value = row["value"]
    mode = value.get("mode") if isinstance(value, dict) else None
    confirmed = value.get("recovery_confirmed", False) if isinstance(value, dict) else False
    skipped = value.get("skipped_steps", ()) if isinstance(value, dict) else ()
    closed = value.get("closed", False) if isinstance(value, dict) else False
    return {
        "mode": mode if mode in ("trial", "real") else None,
        "recoveryConfirmed": confirmed is True,
        "skippedSteps": tuple(sorted(set(x for x in skipped if type(x) is int and 1 <= x <= 6))),
        "closed": closed is True,
    }, row["revision"]


def _machine_reason(conn) -> str | None:
    row = (
        conn.execute(select(t.system_status.c.report, t.system_status.c.checked_at)).mappings().one_or_none()
    )
    if row is None or row["checked_at"] is None:
        return "machine_status_unavailable"
    if datetime.now(UTC) - row["checked_at"] > timedelta(seconds=60):
        return "machine_status_stale"
    report = row["report"] or {}
    tools = {item.get("id"): item.get("state") for item in report.get("tools", ()) if isinstance(item, dict)}
    if any(tools.get(name) != "ready" for name in ("gitleaks", "semgrep")):
        return "machine_tool_unavailable"
    backup = report.get("backup") or {}
    free_bytes = backup.get("freeBytes", (report.get("storage") or {}).get("freeBytes"))
    if type(free_bytes) is not int:
        return "machine_storage_unknown"
    if free_bytes < 5 * 1024**3:
        return "machine_storage_low"
    health = readiness(conn, policy=EnginePolicy())
    if health.worker != "ok":
        return "worker_" + health.worker
    if health.service_paused:
        return "service_paused"
    return None


def _mode_reason(conn, settings, mode: str | None) -> str | None:
    if mode is None:
        return "run_mode_not_chosen"
    if mode == "real" and run_values(conn, settings)["execution"] == "simulated":
        return "real_execution_off"
    return None


def _cli_reason(conn) -> str | None:
    profiles = (
        conn.execute(
            select(t.runtime_profile.c.cli).where(
                t.runtime_profile.c.status == "enabled", t.runtime_profile.c.cli.in_(("claude", "codex"))
            )
        )
        .scalars()
        .all()
    )
    if not profiles:
        return "no_enabled_cli"
    providers = {"claude": "anthropic", "codex": "openai"}
    for cli in profiles:
        usable = conn.scalar(
            select(t.runtime_account.c.id)
            .where(
                t.runtime_account.c.provider == providers[cli],
                t.runtime_account.c.status == "active",
                t.runtime_account.c.enabled.is_(True),
                t.runtime_account.c.needs_signin_at.is_(None),
            )
            .limit(1)
        )
        if usable is not None:
            return None
    return "no_usable_cli"


def _view(conn, app_state) -> FirstRunView:
    saved, revision = _saved(conn)
    reasons: list[str | None] = [
        None if saved["recoveryConfirmed"] else "recovery_not_confirmed",
        _machine_reason(conn),
        _mode_reason(conn, app_state.settings, saved["mode"]),
        _cli_reason(conn),
        None,
        None,
    ]
    if saved["mode"] == "trial":
        reasons[3] = "trial_mode"
    has_repository = conn.scalar(
        select(t.repository_binding.c.project_id)
        .where(
            t.repository_binding.c.archived_at.is_(None),
            t.repository_binding.c.status == "ready",
            t.repository_binding.c.remote_sha.is_not(None),
        )
        .limit(1)
    )
    reasons[4] = (
        None
        if has_repository is not None
        else "trial_mode"
        if saved["mode"] == "trial"
        else "repository_not_connected"
    )
    sent_request = conn.scalar(select(t.request.c.id).where(t.request.c.draft.is_(False)).limit(1))
    reasons[5] = None if sent_request is not None else "first_request_not_sent"

    completed = [reason is None for reason in reasons]
    skipped = set(saved["skippedSteps"])
    if sent_request is not None:
        skipped.clear()
    states: list[FirstRunStep] = []
    first_open = True
    for index, (step_id, reason) in enumerate(zip(_STEPS, reasons, strict=True), start=1):
        if completed[index - 1]:
            state: Literal["done", "current", "waiting", "skipped"] = "done"
            code = None
        elif saved["mode"] == "trial" and index in (4, 5):
            state, code = "skipped", "trial_mode"
        elif index in skipped:
            state, code = "skipped", "left_for_later"
        elif first_open:
            state, code = "current", reason
            first_open = False
        else:
            state, code = "waiting", reason
        states.append(FirstRunStep(id=step_id, state=state, reason=code))
    policy = active_policy(conn, app_state.budget_policy, None)
    closed = saved["closed"] or sent_request is not None
    return FirstRunView(
        mode=saved["mode"],
        recoveryConfirmed=saved["recoveryConfirmed"],
        recoveryReminder=not saved["recoveryConfirmed"],
        skippedSteps=saved["skippedSteps"],
        closed=closed,
        dailyTokenLimit=policy.project_day_tokens,
        revision=revision,
        etag=etag_of("first-run", revision),
        steps=tuple(states),
    )


def _owner(actor: Actor) -> None:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")


@router.get("/api/v1/first-run", response_model=FirstRunView)
def first_run_get(
    http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> FirstRunView:
    _owner(actor)
    with http.app.state.engine.connect() as conn:
        result = _view(conn, http.app.state)
    response.headers["ETag"] = result.etag
    return result


@router.post("/api/v1/first-run", response_model=FirstRunView)
def first_run_change(body: FirstRunBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    _owner(actor)
    ctx = _context(None, http, actor)
    changes = body.model_dump(exclude_unset=True, exclude={"revision"})
    if not changes:
        raise ApiError(422, "invalid_request", "The request is not valid")
    fingerprint = _fingerprint("first-run", body, ctx.if_match)

    def replay(conn):
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.action == "first_run.changed",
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
        return Recorded(saved.detail["response"])

    def handle(conn):
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": lock_key("settings", "", "setting", "first_run")},
        )
        previous, revision = _saved(conn)
        if failure := check_version(
            "first-run", body.revision, if_match=ctx.if_match, seen_revision=revision
        ):
            return failure
        next_value = {
            "mode": previous["mode"],
            "recovery_confirmed": previous["recoveryConfirmed"],
            "skipped_steps": list(previous["skippedSteps"]),
            "closed": previous["closed"],
        }
        if "mode" in changes:
            next_value["mode"] = changes["mode"]
        if "recoveryConfirmed" in changes:
            next_value["recovery_confirmed"] = changes["recoveryConfirmed"]
        if "skippedSteps" in changes:
            next_value["skipped_steps"] = sorted(set(changes["skippedSteps"] or ()))
        if "closed" in changes:
            next_value["closed"] = changes["closed"]
        stmt = pg_insert(t.safe_setting).values(
            key="first_run",
            value=next_value,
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
        view = _view(conn, http.app.state)
        response = view.model_dump(mode="json", by_alias=True)
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=None,
                action="first_run.changed",
                at=func.clock_timestamp(),
                detail={
                    "revision": revision + 1,
                    "changed_fields": sorted(changes),
                    "command_key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "response": response,
                },
            )
        )
        return Recorded(response)

    result = run_command(ctx, "first-run", "first-run", body, handle, replay=replay)
    if result.status_code != 200:
        return result
    saved_response = json.loads(bytes(result.body))["value"]
    return Response(
        content=json.dumps(saved_response),
        status_code=200,
        media_type="application/json",
        headers={"ETag": saved_response["etag"]},
    )
