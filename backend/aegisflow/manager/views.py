"""Ảnh chụp công việc Manager, chỉ trong project được phép đọc."""

from collections import defaultdict
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from aegisflow.api.decisions import missing
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.manager.decide import accepted_cases
from aegisflow.manager.question import ManagerQuestion, plain
from aegisflow.manager.question import views as question_views
from aegisflow.manager.settings import read
from aegisflow.manager.ticket import Action
from aegisflow.runtime.accounts import PROVIDERS

router = APIRouter()


class FixEvidence(Contract):
    path: str | None
    line: int | None
    text: str


class FixAccount(Contract):
    id: str
    label: str | None
    cli: Literal["claude", "codex"]
    model: str


class FixCurrent(Contract):
    runId: str
    taskKey: str | None
    stageId: str


class ManagerFixView(Contract):
    id: str
    at: str
    endedAt: str | None
    state: Literal["fixing", "resolved", "asking", "stopped"]
    source: Literal["rule", "llm"]
    taskKey: str | None
    stageId: str | None
    runId: str | None
    errorKind: str
    cause: str | None
    action: Action | Literal["wait_and_check"]
    targetTaskKey: str | None
    guidance: str | None
    evidence: tuple[FixEvidence, ...]
    account: FixAccount | None
    tokens: int | None
    current: FixCurrent | None


class ManagerWork(Contract):
    enabled: bool
    used: int
    limit: int
    perTask: int
    fixes: tuple[ManagerFixView, ...]
    question: ManagerQuestion | None


class QuestionItem(Contract):
    projectId: str
    projectName: str
    requestId: str
    requestKey: str
    title: str
    question: ManagerQuestion


class QuestionList(Contract):
    items: tuple[QuestionItem, ...]


def open_questions():
    q, r = t.manager_question, t.request
    return (
        select(q)
        .join(r, (r.c.project_id == q.c.project_id) & (r.c.id == q.c.request_id))
        .where(q.c.closed_at.is_(None), r.c.status == "blocked", r.c.blocked_reason == "manager_question")
    )


def work(conn, project_id, request_id, actor):
    def scope(table):
        return table.c.project_id == project_id, table.c.request_id == request_id

    if "\x00" in request_id or not conn.scalar(
        select(t.request.c.id).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
    ):
        raise missing()
    settings = read(conn)
    used = conn.scalar(
        select(func.count()).select_from(t.manager_case).where(*scope(t.manager_case), accepted_cases())
    )
    cases = conn.execute(
        select(t.manager_case)
        .where(*scope(t.manager_case))
        .order_by(t.manager_case.c.created_at.desc(), t.manager_case.c.id.desc())
        .limit(50)
    ).all()
    rules = conn.execute(
        select(t.manager_decision)
        .where(
            *scope(t.manager_decision),
            t.manager_decision.c.source == "policy",
            ~((t.manager_decision.c.cause == "route") & (t.manager_decision.c.action == "choose")),
        )
        .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.id.desc())
        .limit(50)
    ).all()
    runs = {r.id: r for r in conn.execute(select(t.stage_run).where(*scope(t.stage_run)))}
    attempts = conn.execute(select(t.attempt).where(*scope(t.attempt)).order_by(t.attempt.c.generation)).all()
    errors = {r.stage_run_id: r.error_kind for r in attempts if r.error_kind is not None}
    grants = {
        (r.logical_job, r.cause, r.ordinal): runs.get(r.stage_run_id)
        for r in conn.execute(select(t.retry_grant).where(*scope(t.retry_grant)))
    }
    keys = {r.id: r.key for r in conn.execute(select(t.task).where(*scope(t.task)))}
    questions = conn.execute(
        select(t.manager_question)
        .where(*scope(t.manager_question))
        .order_by(t.manager_question.c.created_at.desc(), t.manager_question.c.id.desc())
    ).all()
    asking = {q.case_id for q in questions if q.closed_at is None}
    # Tổng token gồm cả phiếu bị từ chối; thiếu một receipt thì tổng chưa biết.
    calls = defaultdict(list)
    for row in conn.execute(
        select(
            t.manager_call,
            t.runtime_account.c.label,
            t.runtime_account.c.provider,
            t.usage_record.c.payload.label("usage"),
        )
        .outerjoin(t.runtime_account, t.runtime_account.c.id == t.manager_call.c.account_id)
        .outerjoin(
            t.usage_record,
            (t.usage_record.c.project_id == t.manager_call.c.project_id)
            & (t.usage_record.c.id == t.manager_call.c.usage_id),
        )
        .where(
            t.manager_call.c.project_id == project_id,
            t.manager_call.c.case_id.in_([c.id for c in cases]),
            t.manager_call.c.state != "not_sent",
        )
        .order_by(t.manager_call.c.created_at, t.manager_call.c.id)
    ):
        calls[row.case_id].append(row)
    fallbacks = set(
        conn.scalars(
            select(t.manager_decision.c.event_key).where(
                *scope(t.manager_decision), t.manager_decision.c.code == "manager_fallback"
            )
        )
    )
    fixes = []
    for case in cases:
        ticket = case.ticket or {}
        repair = runs.get(case.repair_run_id)
        current = next(
            (
                r
                for r in runs.values()
                if repair is not None
                and case.outcome == "pending"
                and case.id not in asking
                and r.plan_version == repair.plan_version
                and r.step_index >= repair.step_index
                and r.status in ("queued", "running")
                and r.reason != "superseded"
            ),
            None,
        )
        own = calls[case.id]
        account = own[-1] if own else None
        cli = next(
            (cli for cli, provider in PROVIDERS.items() if account and account.provider == provider), None
        )
        counts = [(c.usage or {}).get("input_total") for c in own] + [
            (c.usage or {}).get("output_total") for c in own
        ]
        tokens = (
            sum(n for n in counts if n is not None) if counts and all(n is not None for n in counts) else None
        )
        source = "llm" if own or (ticket and f"{case.id}:fallback" not in fallbacks) else "rule"
        fixes.append(
            ManagerFixView(
                id=case.id,
                at=case.created_at.isoformat(),
                endedAt=case.ended_at.isoformat() if case.ended_at else None,
                state="asking"
                if case.id in asking
                else "resolved"
                if case.outcome == "resolved"
                else "fixing"
                if case.state in ("queued", "asking") or case.outcome == "pending"
                else "stopped",
                source=source,
                taskKey=keys.get(case.task_id),
                stageId=case.stage_id,
                runId=case.stage_run_id,
                errorKind=case.error_kind,
                cause=plain(ticket["cause"])
                if ticket and source == "llm" and f"{case.id}:fallback" not in fallbacks
                else None,
                action=case.action or "ask_owner",
                targetTaskKey=ticket.get("target_task"),
                guidance=plain(ticket["guidance"]) if ticket.get("guidance") and source == "llm" else None,
                evidence=tuple(
                    FixEvidence(
                        path=e["source"]
                        if "/" in e["source"]
                        and not e["source"].startswith("/")
                        and ".." not in e["source"].split("/")
                        and plain(e["source"]) == e["source"]
                        else None,
                        line=e["line"],
                        text=plain(e["text"]),
                    )
                    for e in (ticket.get("evidence", ())[:5] if source == "llm" else ())
                ),
                account=FixAccount(
                    id=account.account_id,
                    label=plain(account.label) if account.label else None,
                    cli=cast(Literal["claude", "codex"], cli),
                    model=account.model,
                )
                if account and cli in ("claude", "codex")
                else None,
                tokens=tokens if source == "llm" else None,
                current=FixCurrent(
                    runId=current.id, taskKey=keys.get(current.task_id), stageId=current.stage_id
                )
                if current and current.status in ("queued", "running")
                else None,
            )
        )
    for rule in rules:
        run = runs.get(rule.stage_run_id)
        current = (
            grants.get((rule.stage_run_id, rule.cause, (rule.after or {}).get("grant_ordinal")))
            if rule.action == "granted"
            else None
        )
        current = current or run
        live = current is not None and current.status in ("queued", "running")
        fixes.append(
            ManagerFixView(
                id=rule.id,
                at=rule.at.isoformat(),
                endedAt=None if live else rule.at.isoformat(),
                state="fixing"
                if live and rule.action == "granted"
                else "resolved"
                if current and current.status == "succeeded" and rule.action == "granted"
                else "stopped",
                source="rule",
                taskKey=keys.get(run.task_id) if run else None,
                stageId=run.stage_id if run else None,
                runId=rule.stage_run_id,
                errorKind=errors.get(rule.stage_run_id, rule.cause),
                cause=None,
                action="retry_with_guidance" if rule.action == "granted" else "ask_owner",
                targetTaskKey=None,
                guidance=None,
                evidence=(),
                account=None,
                tokens=None,
                current=FixCurrent(
                    runId=current.id, taskKey=keys.get(current.task_id), stageId=current.stage_id
                )
                if current and live and rule.action == "granted"
                else None,
            )
        )
    chosen = next((q for q in questions if q.closed_at is None), None)
    if chosen is None and questions and questions[0].answered_at is not None:
        chosen = questions[0]
    question = question_views(conn, (chosen,), actor)[0] if chosen else None
    return ManagerWork(
        enabled=settings.enabled,
        used=used,
        limit=settings.perRequest,
        perTask=settings.perTask,
        fixes=tuple(sorted(fixes, key=lambda f: (f.at, f.id), reverse=True)[:50]),
        question=question,
    )


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/manager")
def manager_work(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> ManagerWork:
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            return work(conn, project_id, request_id, actor)


def questions_query(actor_id):
    q, p, r, member = t.manager_question, t.project, t.request, t.project_member
    return (
        open_questions()
        .add_columns(p.c.name, r.c.key, r.c.title)
        .join(p, p.c.id == q.c.project_id)
        .join(member, (member.c.project_id == p.c.id) & (member.c.actor_id == actor_id))
        .order_by(q.c.created_at.desc(), q.c.project_id, q.c.id)
    )


@router.get("/api/v1/manager/questions")
def manager_questions(http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> QuestionList:
    query = questions_query(actor.id)
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            rows = conn.execute(query).all()
            questions = question_views(conn, rows, actor)
            return QuestionList(
                items=tuple(
                    QuestionItem(
                        projectId=r.project_id,
                        projectName=plain(r.name),
                        requestId=r.request_id,
                        requestKey=r.key,
                        title=plain(r.title),
                        question=question,
                    )
                    for r, question in zip(rows, questions, strict=True)
                )
            )
