"""Trạng thái runtime chỉ đọc."""

import hashlib
from datetime import datetime, timedelta
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, func, select

from aegisflow.admin.owner import OwnerError
from aegisflow.admin.runtime import set_enabled_in_transaction
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    Recorded,
    check_version,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.contracts.base import Contract, Flag, Revision, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.effective_settings import effective
from aegisflow.orchestration.cli_scope import enabled_clis
from aegisflow.orchestration.health import readiness
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.route_rules import Cli, Tier
from aegisflow.orchestration.routes import RouteAccount, StageRoute, stage_routes
from aegisflow.orchestration.selector import (
    Chosen,
    Refused,
    RouteCode,
    Step,
    Wait,
    load_facts,
    model_defaults,
    select_route,
    settings_model_defaults,
)
from aegisflow.runtime.conformance import EXCEPTIONS
from aegisflow.runtime.gates import profile_reasons
from aegisflow.runtime.profiles import known_profiles
from aegisflow.settings import Settings
from aegisflow.usage.parser import supports


def configured_accounts(settings: Settings) -> tuple[tuple[str, str], ...]:
    return tuple(
        (cli, account_id)
        for cli, account_id in (("claude", settings.claude_account), ("codex", settings.codex_account))
        if account_id
    )


router = APIRouter()
_PROBE_STALE = timedelta(minutes=30)


class ProfileView(View):
    id: str
    cli: str
    os: str
    backend: str | None
    status: str
    lockReasons: tuple[str, ...]
    certifiedVersion: str | None
    installedVersion: str | None
    certifiedAt: datetime | None
    enabledAt: datetime | None
    checkedAt: datetime | None
    revision: int
    etag: str
    recheckNeeded: bool
    runningStages: int
    report: "ProfileReportView | None"


class ProfileCaseView(View):
    name: str
    result: str
    reasonCode: str | None


class ProfileExceptionView(View):
    code: str
    text: str


class ProfileReportView(View):
    status: str
    version: str | None
    time: datetime
    cases: tuple[ProfileCaseView, ...]
    exceptions: tuple[ProfileExceptionView, ...]


class ProfileEnableBody(Contract):
    revision: Revision
    acceptTerms: Flag
    acceptExceptions: tuple[str, ...] = ()


class ProfileDisableBody(Contract):
    revision: Revision


class AccountView(View):
    id: str
    provider: str
    label: str
    status: str
    createdAt: datetime
    revokedAt: datetime | None
    usedBy: tuple[str, ...]
    lastRunAt: datetime | None


class SlotsView(View):
    inUse: int | None
    limit: int = 3


class QuotaView(View):
    cli: str
    lastExhaustedAt: datetime | None
    lastSucceededAt: datetime | None
    state: Literal["exhausted", "ok", "unknown"]


class RunningView(View):
    projectId: str
    projectName: str
    requestKey: str
    stageId: str
    taskKey: str | None
    cli: str | None
    model: str | None
    accountLabel: str | None
    startedAt: datetime
    heartbeatAt: datetime | None


class ChoiceAccount(View):
    id: str
    label: str


class SkippedView(View):
    account: ChoiceAccount | None
    cli: Cli | None
    code: RouteCode


class ChoiceView(View):
    tier: Tier
    cli: Cli | None
    model: str | None
    account: ChoiceAccount | None
    reason: RouteCode | None
    nextTryAt: datetime | None
    skipped: tuple[SkippedView, ...]


class RoleView(View):
    role: str
    order: tuple[Cli, ...]
    level: Literal["cheap", "strong", "risk"]
    choices: tuple[ChoiceView, ...]


class RuntimeView(View):
    running: tuple[RunningView, ...]
    runningTotal: int
    profiles: tuple[ProfileView, ...]
    accounts: tuple[AccountView, ...]
    slots: SlotsView
    routes: tuple[StageRoute, ...]
    roles: tuple[RoleView, ...]
    rolesProblem: str | None
    quota: tuple[QuotaView, ...]


def _profile_command_context(http: Request, actor: Actor) -> CommandContext:
    return CommandContext(
        engine=http.app.state.engine,
        sessions=http.app.state.sessions,
        token=http.state.token,
        actor=actor,
        project_id="",
        idempotency_key=http.headers.get("idempotency-key", ""),
        if_match=http.headers.get("if-match"),
        trace_id=http.state.trace_id,
        global_scope=True,
    )


def _change_profile(
    profile_id: str,
    body: ProfileEnableBody | ProfileDisableBody,
    http: Request,
    actor: Actor,
    *,
    enabled: bool,
):
    ctx = _profile_command_context(http, actor)
    action = "enable" if enabled else "disable"
    command_key_hash = hashlib.sha256(ctx.idempotency_key.encode()).hexdigest()
    request_hash = hashlib.sha256(
        canonical_json([action, profile_id, body.model_dump(mode="json"), ctx.if_match])
    ).hexdigest()

    def handle(conn: Connection):
        row = (
            conn.execute(
                select(t.runtime_profile).where(t.runtime_profile.c.id == profile_id).with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return Blocked(("profile_not_found",))
        if failure := check_version(
            profile_id, row["revision"], if_match=ctx.if_match, seen_revision=body.revision
        ):
            return failure
        if enabled:
            if row["status"] not in ("certified", "disabled") or row["report"] is None:
                return Blocked(("profile_not_certified",))
            probe = (
                conn.execute(select(t.runtime_probe).where(t.runtime_probe.c.profile_id == profile_id))
                .mappings()
                .one_or_none()
            )
            report_profile = row["report"].get("profile", {})
            if (
                probe is None
                or probe["version"] != row["cli_version"]
                or probe["sha256"] != row["binary_sha256"]
                or report_profile.get("version") != row["cli_version"]
                or report_profile.get("binary_sha256") != row["binary_sha256"]
            ):
                return Blocked(("version_changed",))
            assert isinstance(body, ProfileEnableBody)
            if not body.acceptTerms:
                return Blocked(("terms_not_accepted",))
            try:
                set_enabled_in_transaction(
                    conn,
                    profile_id,
                    enabled=True,
                    accept_terms=body.acceptTerms,
                    accept_exceptions=body.acceptExceptions,
                    actor_id=actor.id,
                    audit_metadata={
                        "commandKeyHash": command_key_hash,
                        "requestHash": request_hash,
                        "revision": row["revision"] + 1,
                    },
                )
            except OwnerError as error:
                if "exceptions must be accepted" in str(error):
                    return Blocked(("exceptions_not_accepted",))
                return Blocked(("profile_not_certified",))
        else:
            set_enabled_in_transaction(
                conn,
                profile_id,
                enabled=False,
                actor_id=actor.id,
                audit_metadata={
                    "commandKeyHash": command_key_hash,
                    "requestHash": request_hash,
                    "revision": row["revision"] + 1,
                },
            )
        return Recorded({"profileId": profile_id, "revision": row["revision"] + 1})

    def replay(conn: Connection):
        saved = conn.execute(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == ("runtime.enable" if enabled else "runtime.disable"),
                t.audit_log.c.detail["profile"].as_string() == profile_id,
                t.audit_log.c.detail["commandKeyHash"].as_string() == command_key_hash,
            )
            .order_by(t.audit_log.c.at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if saved is None:
            return None
        if saved.get("requestHash") != request_hash:
            return Conflict("idempotency_conflict")
        return Recorded({"profileId": profile_id, "revision": saved["revision"]})

    return run_command(
        ctx,
        "runtime-profile-enable" if enabled else "runtime-profile-disable",
        profile_id,
        body,
        handle,
        replay=replay,
    )


@router.post("/api/v1/runtime/profiles/{profile_id}/enable")
def enable_profile(
    profile_id: str,
    body: ProfileEnableBody,
    http: Request,
    actor: Annotated[Actor, Depends(writer)],
):
    return _change_profile(profile_id, body, http, actor, enabled=True)


@router.post("/api/v1/runtime/profiles/{profile_id}/disable")
def disable_profile(
    profile_id: str,
    body: ProfileDisableBody,
    http: Request,
    actor: Annotated[Actor, Depends(writer)],
):
    return _change_profile(profile_id, body, http, actor, enabled=False)


def quota_state(
    now: datetime, exhausted: datetime | None, succeeded: datetime | None
) -> Literal["exhausted", "ok", "unknown"]:
    latest = max((value for value in (exhausted, succeeded) if value is not None), default=None)
    if latest is None or latest <= now - timedelta(hours=6):
        return "unknown"
    return "exhausted" if exhausted == latest else "ok"


def profile_report_view(profile_id: str, profile, report) -> ProfileReportView | None:
    if not isinstance(report, dict) or profile is None or profile.certified_at is None:
        return None
    details = report.get("profile")
    details = details if isinstance(details, dict) else {}
    cases = report.get("cases")
    exceptions = report.get("exceptions")
    exception_text = EXCEPTIONS.get(profile_id, {})
    return ProfileReportView(
        status=report.get("status", "unknown"),
        version=details.get("version"),
        time=profile.certified_at,
        cases=tuple(
            ProfileCaseView(
                name=str(case.get("id", "unknown")),
                result=str(case.get("status", "unknown")),
                reasonCode=(
                    str(case.get("reason_code", case.get("reason")))
                    if case.get("reason_code", case.get("reason")) is not None
                    else None
                ),
            )
            for case in cases
            if isinstance(case, dict)
        )
        if isinstance(cases, list)
        else (),
        exceptions=tuple(
            ProfileExceptionView(code=str(code), text=exception_text.get(str(code), ""))
            for code in exceptions
        )
        if isinstance(exceptions, list)
        else (),
    )


def route_choice(
    facts,
    registry,
    stage,
    settings,
    allowed,
    now,
    risk: Literal["low", "med", "high"] = "low",
    *,
    stage_id=None,
) -> Chosen | Wait | Refused:
    policy = EnginePolicy(model_defaults=settings_model_defaults(settings))
    assert registry.route_rules is not None
    return select_route(
        facts,
        Step(),
        registry.route_rules,
        stage,
        risk,
        False,
        allowed,
        allowed,
        None,
        model_defaults(policy),
        now,
        stage_id=stage_id,
    )


def real_route(facts, registry, stage_id, settings, accounts, allowed, now):
    stage = registry.stages[stage_id]
    choice = route_choice(facts, registry, stage, settings, allowed, now, stage_id=stage_id)
    selected = next((a for a in accounts if isinstance(choice, Chosen) and a.id == choice.account_id), None)
    return StageRoute(
        id=stage_id,
        label=stage.label,
        cli=choice.cli if not isinstance(choice, Refused) else stage.cli.default,
        model=choice.model if isinstance(choice, Chosen) else None,
        account=RouteAccount(id=selected.id, label=selected.label, status=selected.status)
        if selected
        else None,
        reason=None if isinstance(choice, Chosen) else choice.reason,
    )


def role_views(facts, registry, settings, accounts, allowed, now):
    rules = registry.route_rules
    assert rules is not None
    by_id = {a.id: a for a in accounts}
    fact_by_id = {a.id: a for a in facts.accounts}
    result = []
    seen = set()
    for stage in registry.stages.values():
        if stage.kind != "llm" or stage.role in seen:
            continue
        seen.add(stage.role)
        rule = rules.roles[stage.role]
        choices = []
        for risk in ("low", "high") if rule.tier == "risk" else ("low",):
            choice = route_choice(facts, registry, stage, settings, allowed, now, risk)
            selected = by_id.get(choice.account_id) if isinstance(choice, (Chosen, Wait)) else None
            skipped = []
            for identifier, code in choice.skipped:
                account = by_id.get(identifier)
                fact = fact_by_id.get(identifier)
                cli = (
                    fact.cli if fact else cast(Cli, identifier) if identifier in ("claude", "codex") else None
                )
                skipped.append(
                    SkippedView(
                        account=ChoiceAccount(id=account.id, label=account.label) if account else None,
                        cli=cli,
                        code=code,
                    )
                )
            choices.append(
                ChoiceView(
                    tier=("strong" if risk == "high" else "cheap") if rule.tier == "risk" else rule.tier,
                    cli=choice.cli if not isinstance(choice, Refused) else None,
                    model=choice.model if isinstance(choice, Chosen) else None,
                    account=ChoiceAccount(id=selected.id, label=selected.label) if selected else None,
                    reason=choice.reason,
                    nextTryAt=getattr(choice, "next_try_at", None),
                    skipped=tuple(skipped),
                )
            )
        result.append(RoleView(role=stage.role, order=rule.cli, level=rule.tier, choices=tuple(choices)))
    return tuple(result)


def real_routes(conn, registry, settings, accounts, now):
    facts = load_facts(conn, now)
    allowed = frozenset(cast(tuple[Cli, ...], enabled_clis(conn)))
    return tuple(
        real_route(facts, registry, identifier, settings, accounts, allowed, now)
        for identifier, stage in registry.stages.items()
        if stage.kind == "llm" and stage.cli is not None and stage.model_tier is not None
    )


@router.get("/api/v1/runtime")
def runtime(http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> RuntimeView:
    if actor.kind != "owner":
        raise ApiError(404, "not_found", "Not found")
    with http.app.state.engine.connect() as conn:
        settings = effective(conn, http.app.state.settings)
        now = conn.scalar(select(func.clock_timestamp()))
        paused = bool(
            conn.scalar(select(t.service_state.c.paused).where(t.service_state.c.singleton.is_(True)))
        )
        profiles = {row.id: row for row in conn.execute(select(t.runtime_profile)).mappings()}
        probes = {row.profile_id: row for row in conn.execute(select(t.runtime_probe)).mappings()}
        accounts = (
            conn.execute(
                select(t.runtime_account, func.max(t.runtime_attempt.c.created_at).label("last_run_at"))
                .outerjoin(t.runtime_attempt, t.runtime_attempt.c.account_id == t.runtime_account.c.id)
                .group_by(*t.runtime_account.c)
            )
            .mappings()
            .all()
        )
        quota_rows = conn.execute(
            select(
                t.attempt.c.cli,
                func.max(t.attempt.c.ended_at).filter(t.attempt.c.error_kind == "quota").label("exhausted"),
                func.max(t.attempt.c.ended_at)
                .filter(t.attempt.c.error_kind.is_(None), t.stage_run.c.status == "succeeded")
                .label("succeeded"),
            )
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.attempt.c.project_id)
                & (t.stage_run.c.id == t.attempt.c.stage_run_id),
            )
            .where(t.attempt.c.ended_at.is_not(None), t.attempt.c.cli.is_not(None))
            .group_by(t.attempt.c.cli)
        ).all()
        running = conn.execute(
            select(
                t.project.c.id.label("project_id"),
                t.project.c.name.label("project_name"),
                t.request.c.key.label("request_key"),
                t.stage_run.c.stage_id,
                t.task.c.key.label("task_key"),
                t.attempt.c.cli,
                t.attempt.c.model,
                t.runtime_account.c.label.label("account_label"),
                t.attempt.c.started_at,
                t.attempt.c.heartbeat_at,
                func.count().over().label("total"),
            )
            .select_from(t.attempt)
            .join(t.project, t.project.c.id == t.attempt.c.project_id)
            .join(
                t.request,
                (t.request.c.project_id == t.attempt.c.project_id)
                & (t.request.c.id == t.attempt.c.request_id),
            )
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.attempt.c.project_id)
                & (t.stage_run.c.id == t.attempt.c.stage_run_id),
            )
            .outerjoin(
                t.task,
                (t.task.c.project_id == t.stage_run.c.project_id) & (t.task.c.id == t.stage_run.c.task_id),
            )
            .outerjoin(
                t.runtime_attempt,
                (t.runtime_attempt.c.project_id == t.attempt.c.project_id)
                & (t.runtime_attempt.c.attempt_id == t.attempt.c.id),
            )
            .outerjoin(t.runtime_account, t.runtime_account.c.id == t.runtime_attempt.c.account_id)
            .where(t.attempt.c.ended_at.is_(None))
            .order_by(t.attempt.c.started_at, t.attempt.c.project_id, t.attempt.c.id)
            .limit(50)
        ).all()
        running_by_profile = dict(
            conn.execute(
                select(t.runtime_attempt.c.profile_id, func.count())
                .join(
                    t.attempt,
                    (t.attempt.c.project_id == t.runtime_attempt.c.project_id)
                    & (t.attempt.c.id == t.runtime_attempt.c.attempt_id),
                )
                .where(t.attempt.c.ended_at.is_(None))
                .group_by(t.runtime_attempt.c.profile_id)
            ).all()
        )
        real = (
            real_routes(conn, http.app.state.registry, settings, accounts, now)
            if settings.execution != "simulated"
            else None
        )
        registry = http.app.state.registry
        roles_problem = None
        if http.app.state.agent_bundle is not None:
            try:
                version = agent_versions.effective(conn, http.app.state.agent_bundle)
                registry = agent_versions.load(conn, version).registry
            except AgentVersionError as exc:
                roles_problem = exc.code
        roles = (
            role_views(
                load_facts(conn, now),
                registry,
                settings,
                accounts,
                frozenset(cast(tuple[Cli, ...], enabled_clis(conn))),
                now,
            )
            if real is not None and roles_problem is None
            else ()
        )
        live = readiness(conn, policy=EnginePolicy()).worker == "ok"
        used = (
            conn.scalar(
                select(func.count())
                .select_from(t.runtime_attempt)
                .where(t.runtime_attempt.c.closed_at.is_(None))
            )
            if live
            else None
        )
    items = []
    for identifier, unsupported in known_profiles().items():
        profile = profiles.get(identifier)
        probe = probes.get(identifier)
        if unsupported:
            reasons = ["service_paused", "not_supported"] if paused else ["not_supported"]
        else:
            reasons = list(profile_reasons(profile, paused=paused))
            if (
                profile
                and not supports(f"{profile.cli}/{profile.cli_version}")
                and "cli_version_unknown" not in reasons
            ):
                reasons.append("cli_version_unknown")
            if probe is None or probe.checked_at < now - _PROBE_STALE:
                reasons.append("probe_stale")
            elif (
                probe.version
                and not supports(f"{identifier.rsplit('-', 1)[0]}/{probe.version}")
                and "cli_version_unknown" not in reasons
            ):
                reasons.append("cli_version_unknown")
            elif probe.reason and probe.reason not in reasons:
                reasons.append(probe.reason)
            elif profile and profile.certified_at and probe.version != profile.cli_version:
                reasons.append("version_changed")
        cli, system = identifier.rsplit("-", 1)
        items.append(
            ProfileView(
                id=identifier,
                cli=cli,
                os=system,
                backend=profile.backend if profile else None,
                status=profile.status if profile else "blocked",
                lockReasons=tuple(reasons),
                certifiedVersion=profile.cli_version if profile and profile.certified_at else None,
                installedVersion=probe.version if probe else None,
                certifiedAt=profile.certified_at if profile else None,
                enabledAt=profile.enabled_at if profile else None,
                checkedAt=probe.checked_at if probe else None,
                revision=profile.revision if profile else 1,
                etag=etag_of(identifier, profile.revision if profile else 1),
                recheckNeeded=bool(
                    profile
                    and profile.certified_at
                    and probe
                    and (probe.version != profile.cli_version or probe.sha256 != profile.binary_sha256)
                ),
                runningStages=running_by_profile.get(identifier, 0),
                report=profile_report_view(identifier, profile, profile.report if profile else None),
            )
        )
    configured = configured_accounts(settings)
    policy = EnginePolicy(account_ids=configured)
    routes = (
        real
        if real is not None
        else stage_routes(http.app.state.registry, settings, profiles, accounts, policy)
    )
    rows = {row.cli: row for row in quota_rows}
    clis = sorted(
        {identifier.rsplit("-", 1)[0] for identifier in known_profiles()} | {row.cli for row in quota_rows}
    )
    quota = []
    for cli in clis:
        row = rows.get(cli)
        exhausted = row.exhausted if row else None
        succeeded = row.succeeded if row else None
        state = quota_state(now, exhausted, succeeded)
        quota.append(QuotaView(cli=cli, lastExhaustedAt=exhausted, lastSucceededAt=succeeded, state=state))
    return RuntimeView(
        running=tuple(
            RunningView(
                projectId=r.project_id,
                projectName=r.project_name,
                requestKey=r.request_key,
                stageId=r.stage_id,
                taskKey=r.task_key,
                cli=r.cli,
                model=r.model,
                accountLabel=r.account_label,
                startedAt=r.started_at,
                heartbeatAt=r.heartbeat_at,
            )
            for r in running
        ),
        runningTotal=running[0].total if running else 0,
        routes=routes,
        roles=roles,
        rolesProblem=roles_problem,
        quota=tuple(quota),
        profiles=tuple(items),
        accounts=tuple(
            AccountView(
                id=a.id,
                provider=a.provider,
                label=a.label,
                status=a.status,
                createdAt=a.created_at,
                revokedAt=a.revoked_at,
                usedBy=tuple(cli for cli, account_id in configured if account_id == a.id),
                lastRunAt=a.last_run_at,
            )
            for a in accounts
        ),
        slots=SlotsView(inUse=used),
    )
