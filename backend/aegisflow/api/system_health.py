"""Tình trạng Manager từ dữ liệu nội bộ."""

import logging
from datetime import datetime, timedelta
from inspect import signature
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import DateTime, cast, func, select, text

from aegisflow.api.console_rows import waiting_gate
from aegisflow.api.fleet import _role
from aegisflow.api.portfolio import CLOSED_STATUSES, project_daily_usage
from aegisflow.api.request_views import quota_wait_rows
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.evaluation.pointer import active_version
from aegisflow.orchestration.attempts import _LIMITS
from aegisflow.orchestration.health import readiness
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_wait import FIRST_WAIT, RETRY_WAIT
from aegisflow.runtime.capacity import acquire_slot
from aegisflow.usage.policy_rows import active_policies

router = APIRouter()


class HealthGroup(Contract):
    id: Literal[
        "workflow",
        "approvals",
        "cost",
        "github",
        "templates",
        "cli",
        "sandbox",
        "rules_skills",
        "evaluation",
        "knowledge",
        "quality",
    ]
    scope: Literal["system", "projects"]
    state: Literal["ok", "attention", "down", "no_data"]
    reasonCode: str
    params: dict[str, int | float | str | datetime | None]
    checkedAt: datetime
    target: str


class HealthDecision(Contract):
    at: datetime
    projectId: str
    projectName: str
    requestId: str
    requestKey: str
    code: str
    action: str
    rule: str | None
    stageRunId: str | None


class HealthLimits(Contract):
    projectDayTokensMin: int | None
    projectDayTokensMax: int | None
    globalDayTokens: int | None
    warningPercent: int
    sandboxSlots: int
    fixRoundsAfterTests: int
    fixRoundsAfterReview: int
    quotaFirstWaitMinutes: int
    quotaRetryWaitMinutes: int


class SystemHealth(Contract):
    checkedAt: datetime
    groups: tuple[HealthGroup, ...]
    decisions: tuple[HealthDecision, ...]
    limits: HealthLimits


def workflow(conn, http, actor, ids, now):
    health = readiness(conn, policy=EnginePolicy(), now=now)
    counts = dict(
        conn.execute(
            select(t.stage_run.c.status, func.count())
            .where(t.stage_run.c.project_id.in_(ids), t.stage_run.c.status.in_(("running", "queued")))
            .group_by(t.stage_run.c.status)
        ).all()
    )
    params = {"running": counts.get("running", 0), "queued": counts.get("queued", 0)}
    if health.worker == "lost":
        return "down", "worker_lost", {"lastSeenAt": health.last_seen_at}
    if health.worker == "never":
        return "no_data", "worker_never", {}
    if health.service_paused:
        return "attention", "paused", params
    if health.unclaimed:
        return "attention", "unclaimed", {"count": health.unclaimed}
    return "ok", "ready", params


def approvals(conn, http, actor, ids, now):
    g, r = t.gate, t.request
    row = conn.execute(
        select(func.count(), func.min(g.c.opened_at))
        .select_from(g.join(r, (g.c.project_id == r.c.project_id) & (g.c.request_id == r.c.id)))
        .where(g.c.project_id.in_(ids), waiting_gate(), ~r.c.status.in_(CLOSED_STATUSES))
    ).one()
    from aegisflow.manager.views import open_questions

    questions = open_questions().where(t.manager_question.c.project_id.in_(ids)).subquery()
    count, oldest = conn.execute(select(func.count(), func.min(questions.c.created_at))).one()
    stamps = tuple(v for v in (row[1], oldest) if v is not None)
    total = row[0] + count
    return ("ok", "waiting", {"count": total, "oldestAt": min(stamps)}) if total else ("ok", "none", {})


def cost(conn, http, actor, ids, now):
    usage, _ = project_daily_usage(conn, http, actor, ids, now, now - timedelta(days=2))
    policies = active_policies(conn, http.app.state.budget_policy, ids)
    ranked = sorted(
        (
            (tokens * 100 / limit, pid)
            for pid, (tokens, limit) in usage.items()
            if tokens is not None and limit is not None
        ),
        reverse=True,
    )
    for value, project in ranked:
        if value >= 100:
            return "down", "limit_reached", {"percent": value, "projectId": project}
    if any(tokens is None for tokens, _ in usage.values()):
        return "attention", "usage_unknown", {}
    if not ranked:
        return "ok", "no_limit", {}
    for value, project in ranked:
        if value >= policies[project].alert_percent:
            return "attention", "near_limit", {"percent": value, "projectId": project}
    percent, pid = ranked[0]
    return "ok", "within_limit", {"percent": percent, "projectId": pid}


def github(conn, http, actor, ids, now):
    b, o = t.repository_binding, t.repository_operation
    bindings = conn.execute(
        select(b.c.project_id, b.c.id, b.c.error_code, b.c.checked_at).where(
            b.c.project_id.in_(ids), b.c.archived_at.is_(None)
        )
    ).all()
    if not bindings:
        return "no_data", "no_binding", {}
    ops = conn.execute(
        select(o.c.status, o.c.finished_at)
        .join(b, (b.c.project_id == o.c.project_id) & (b.c.id == o.c.repository_id))
        .where(b.c.project_id.in_(ids), b.c.archived_at.is_(None), o.c.finished_at.is_not(None))
        .order_by(o.c.finished_at.desc(), o.c.id.desc())
        .limit(3)
    ).all()
    if len(ops) == 3 and all(row.status == "failed" for row in ops):
        return "down", "operations_failed", {}
    if (ops and ops[0].status == "failed") or any(row.error_code is not None for row in bindings):
        return "attention", "operation_failed", {}
    checked = max((row.checked_at for row in bindings if row.checked_at is not None), default=None)
    return "ok", "ready", {"lastCheckedAt": checked} if checked else {}


def templates(conn, http, actor, ids, now):
    row = conn.execute(
        select(t.bootstrap_operation.c.status)
        .order_by(t.bootstrap_operation.c.created_at.desc(), t.bootstrap_operation.c.intent_id.desc())
        .limit(1)
    ).first()
    if row is None:
        return "no_data", "no_operation", {}
    if row.status in ("failed", "unknown"):
        return "attention", row.status, {}
    return "ok", "ready", {}


def cli(conn, http, actor, ids, now):
    health = readiness(conn, policy=EnginePolicy(), now=now)
    if health.worker != "ok":
        return "no_data", "worker_silent", {}
    profiles = set(
        conn.scalars(select(t.runtime_profile.c.cli).where(t.runtime_profile.c.status == "enabled"))
    )
    if not profiles:
        return "no_data", "no_enabled_cli", {}
    accounts = conn.execute(
        select(t.runtime_account).where(
            t.runtime_account.c.status == "active", t.runtime_account.c.enabled.is_(True)
        )
    ).all()
    providers = {"claude": "anthropic", "codex": "openai"}
    unusable = [
        cli
        for cli in profiles
        if not any(a.provider == providers.get(cli) and a.needs_signin_at is None for a in accounts)
    ]
    if unusable:
        return (
            ("down" if len(unusable) == len(profiles) else "attention"),
            "cli_unusable",
            {"count": len(unusable)},
        )
    waits = quota_wait_rows(http.app.state.registry).subquery()
    count, next_try = conn.execute(
        select(func.count(func.distinct(waits.c.request_id)), func.min(waits.c.not_before)).where(
            waits.c.project_id.in_(ids)
        )
    ).one()
    if count:
        return "attention", "quota_wait", {"count": count, "nextTryAt": next_try}
    active = [
        a
        for a in accounts
        if a.provider in {providers.get(c) for c in profiles} and a.needs_signin_at is None
    ]
    return "ok", "ready", {"count": len(active)}


def sandbox(conn, http, actor, ids, now):
    incident = conn.scalar(
        select(func.count())
        .select_from(t.incident)
        # Hết đĩa thì mọi lượt nhận việc bị từ chối, xem `claim`.
        .where(t.incident.c.closed_at.is_(None), t.incident.c.kind == "disk_low")
    )
    used = conn.scalar(
        select(func.count())
        .select_from(t.runtime_attempt)
        .where(t.runtime_attempt.c.container_started_at.is_not(None), t.runtime_attempt.c.closed_at.is_(None))
    )
    params = {"used": used, "total": signature(acquire_slot).parameters["limit"].default}
    if incident:
        return "down", "disk_low", params
    if readiness(conn, policy=EnginePolicy(), now=now).worker != "ok":
        return "no_data", "worker_silent", params
    return "ok", "ready", params


def rules_skills(conn, http, actor, ids, now):
    config = http.app.state.context_config
    if config is None:
        return "no_data", "not_configured", {}
    unavailable = sum(not skill.available for skill in config.skills)
    params = {"skills": len(config.skills), "unavailable": unavailable}
    return ("attention", "skill_unavailable", params) if unavailable else ("ok", "ready", params)


def evaluation(conn, http, actor, ids, now):
    subject = http.app.state.subject
    version = active_version(conn) or (subject.version if subject else None)
    if version is None:
        return "no_data", "no_run", {}
    row = conn.execute(
        select(t.evaluation_run.c.verdict)
        .where(t.evaluation_run.c.subject_version == version)
        .order_by(t.evaluation_run.c.recorded_at.desc(), t.evaluation_run.c.seq.desc())
        .limit(1)
    ).first()
    if row is None:
        return "no_data", "no_run", {}
    return ("ok", "passed", {}) if row.verdict == "passed" else ("attention", "evaluation_failed", {})


def knowledge(conn, http, actor, ids, now):
    r, learn, source = t.request, t.knowledge_learn_run, t.knowledge_source
    learned = (
        select(learn.c.request_id)
        .where(
            learn.c.project_id == r.c.project_id,
            learn.c.request_id == r.c.id,
            learn.c.merge_sha == r.c.merge["sha"].astext,
        )
        .exists()
    )
    stale = conn.scalar(
        select(func.count())
        .select_from(r)
        .where(
            r.c.project_id.in_(ids),
            r.c.merge["state"].astext == "merged",
            cast(r.c.merge["checked_at"].astext, DateTime(timezone=True)) < now - timedelta(days=1),
            ~learned,
        )
    )
    if stale:
        return "attention", "learning_overdue", {"count": stale}
    sources = conn.scalar(
        select(func.count())
        .select_from(source)
        .where(
            source.c.project_id.in_(ids) | source.c.project_id.is_(None),
            source.c.revoked_at.is_(None),
        )
    )
    runs = conn.scalar(select(func.count()).select_from(learn).where(learn.c.project_id.in_(ids)))
    if not sources and not runs:
        return "no_data", "no_knowledge", {}
    return "ok", "ready", {"sources": sources, "runs": runs}


def quality(conn, http, actor, ids, now):
    a, stage = t.attempt, t.stage_run
    stages = tuple(
        key for key in http.app.state.registry.stages if _role(http.app.state.registry, key) == "verification"
    )
    latest = (
        select(
            a.c.error_kind,
            func.row_number()
            .over(
                partition_by=(a.c.project_id, a.c.request_id),
                order_by=(a.c.started_at.desc(), a.c.id.desc()),
            )
            .label("rank"),
        )
        .join(stage, (stage.c.project_id == a.c.project_id) & (stage.c.id == a.c.stage_run_id))
        .where(
            a.c.project_id.in_(ids),
            stage.c.stage_id.in_(stages),
            a.c.ended_at.is_not(None),
            a.c.ended_at >= now - timedelta(days=7),
        )
        .subquery()
    )
    errors = ("timeout", "crash", "environment_missing", "preview_unavailable", "reconciliation_required")
    count, failures = conn.execute(
        select(func.count(), func.count().filter(latest.c.error_kind.in_(errors))).where(latest.c.rank == 1)
    ).one()
    if not count:
        return "no_data", "no_attempt", {}
    if failures:
        return "attention", "infrastructure_error", {"count": failures}
    return "ok", "ready", {"count": count}


GROUPS = (
    ("workflow", "system", "/runs", workflow),
    ("approvals", "projects", "/approvals", approvals),
    ("cost", "projects", "/cost", cost),
    ("github", "projects", "/workspace/repositories", github),
    ("templates", "system", "/workspace/repositories", templates),
    ("cli", "system", "/workspace/runtime", cli),
    ("sandbox", "system", "/workspace/runtime", sandbox),
    ("rules_skills", "system", "/workspace/agents", rules_skills),
    ("evaluation", "system", "/evaluations", evaluation),
    ("knowledge", "projects", "/knowledge", knowledge),
    ("quality", "projects", "/admin/guardrails", quality),
)


def health_groups(conn, http, actor, ids, now) -> tuple[HealthGroup, ...]:
    groups = []
    for name, scope, target, fn in GROUPS:
        try:
            with conn.begin_nested():
                state, reason, params = fn(conn, http, actor, ids, now)
        except Exception as error:
            logging.getLogger(__name__).warning("health group %s", type(error).__name__)
            state, reason, params = "no_data", "source_unavailable", {}
        groups.append(
            HealthGroup.model_validate(
                dict(
                    id=name,
                    scope=scope,
                    state=state,
                    reasonCode=reason,
                    params=params,
                    checkedAt=now,
                    target=target,
                )
            )
        )
    order = {"down": 0, "attention": 1, "no_data": 2, "ok": 3}
    groups.sort(key=lambda group: order[group.state])
    return tuple(groups)


@router.get("/api/v1/system-health")
def system_health(
    http: Request, actor: Annotated[Actor, Depends(require_actor)], projectId: str | None = None
) -> SystemHealth:
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            now = conn.scalar(select(func.now()))
            if projectId is not None:
                require_project(actor, projectId, conn)
            ids = tuple(
                conn.scalars(
                    select(t.project_member.c.project_id).where(
                        t.project_member.c.actor_id == actor.id,
                        *([t.project_member.c.project_id == projectId] if projectId is not None else []),
                    )
                )
            )
            groups = health_groups(conn, http, actor, ids, now)
            m, r, p = t.manager_decision, t.request, t.project
            rows = conn.execute(
                select(
                    m.c.at,
                    m.c.project_id,
                    p.c.name,
                    m.c.request_id,
                    r.c.key,
                    m.c.code,
                    m.c.action,
                    m.c.rule,
                    m.c.stage_run_id,
                )
                .join(r, (r.c.project_id == m.c.project_id) & (r.c.id == m.c.request_id))
                .join(p, p.c.id == m.c.project_id)
                .where(m.c.project_id.in_(ids), m.c.cause != "route")
                .order_by(m.c.at.desc(), m.c.id.desc())
                .limit(5)
            ).all()
            decisions = [
                dict(
                    at=row.at,
                    projectId=row.project_id,
                    projectName=row.name,
                    requestId=row.request_id,
                    requestKey=row.key,
                    code=row.code,
                    action=row.action,
                    rule=row.rule,
                    stageRunId=row.stage_run_id,
                )
                for row in rows
            ]
            policies = active_policies(conn, http.app.state.budget_policy, (*ids, None))
            project_limits = [
                policies[pid].project_day_tokens
                for pid in ids
                if policies[pid].project_day_tokens is not None
            ]
            policy = policies[None]
            limits = dict(
                projectDayTokensMin=min(project_limits, default=None),
                projectDayTokensMax=max(project_limits, default=None),
                globalDayTokens=policy.global_day_tokens,
                warningPercent=policy.alert_percent,
                sandboxSlots=signature(acquire_slot).parameters["limit"].default,
                fixRoundsAfterTests=_LIMITS["fix"][0],
                fixRoundsAfterReview=_LIMITS["review"][0],
                quotaFirstWaitMinutes=int(FIRST_WAIT.total_seconds() // 60),
                quotaRetryWaitMinutes=int(RETRY_WAIT.total_seconds() // 60),
            )
            return SystemHealth.model_validate(
                dict(checkedAt=now, groups=groups, decisions=decisions, limits=limits)
            )
