"""Câu hỏi bền vững; lựa chọn không mang quyền thực thi từ model."""

import re
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.events import append_event
from aegisflow.manager.decide import _guidance_allowed
from aegisflow.manager.evidence import clean_evidence


class ManagerOption(Contract):
    id: str
    label: str
    effect: str
    needsApproval: bool


class ManagerAnswered(Contract):
    optionId: str | None
    text: str | None
    at: str


class ManagerQuestion(Contract):
    id: str
    revision: int
    etag: str
    at: str
    taskKey: str | None
    stuck: str
    tried: tuple[str, ...]
    question: str
    options: tuple[ManagerOption, ...]
    stillRunning: tuple[str, ...]
    answered: ManagerAnswered | None
    canAnswer: bool


_FIXED = (
    {
        "id": "retry",
        "label": "retry",
        "effect": "retry",
        "needsApproval": False,
    },
    {
        "id": "replan",
        "label": "replan",
        "effect": "replan",
        "needsApproval": True,
    },
    {"id": "cancel", "label": "cancel", "effect": "cancel", "needsApproval": False},
)
_LIMIT = re.compile(r"\b(?:token|money|budget|limit|quota|tiền|ngân sách|hạn mức)\b", re.I)


def plain(value: str) -> str:
    return clean_evidence(value)


def open_question(conn, case, request, at, *, ticket=None, code=None, registry=None):
    scope = (
        t.manager_question.c.project_id == case.project_id,
        t.manager_question.c.request_id == case.request_id,
    )
    if conn.scalar(select(t.manager_question.c.id).where(*scope, t.manager_question.c.case_id == case.id)):
        return
    close_questions(conn, case.project_id, case.request_id, "superseded", at)
    earlier = conn.execute(
        select(t.manager_case.c.action, t.manager_case.c.outcome, t.manager_case.c.stop_reason)
        .where(
            t.manager_case.c.project_id == case.project_id,
            t.manager_case.c.request_id == case.request_id,
            t.manager_case.c.id != case.id,
        )
        .order_by(t.manager_case.c.created_at, t.manager_case.c.id)
    ).all()
    question = ticket.question if ticket is not None else None
    if question and any(
        not _guidance_allowed(o.label + ";" + o.effect, ()) or _LIMIT.search(o.label + " " + o.effect)
        for o in question.options
    ):
        question, code = None, "unsafe_option"
    options = (
        tuple(
            {
                "id": f"option-{i + 1}",
                "label": plain(o.label),
                "effect": plain(o.effect),
                "needsApproval": o.changes_plan,
            }
            for i, o in enumerate(question.options)
        )
        if question
        else _FIXED
    )
    bound_case = conn.execute(
        select(t.manager_case).where(
            t.manager_case.c.project_id == case.project_id, t.manager_case.c.id == case.id
        )
    ).one()
    bound_run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id, t.stage_run.c.id == bound_case.stage_run_id
        )
    ).one()
    binding = {
        "caseRevision": bound_case.revision,
        "runId": bound_run.id,
        "runRevision": bound_run.revision,
        "planVersion": conn.scalar(
            select(func.max(t.plan.c.version)).where(
                t.plan.c.project_id == case.project_id, t.plan.c.request_id == case.request_id
            )
        ),
    }
    payload = {
        "binding": binding,
        "stuck": plain(question.stuck) if question else code or "manager_no_choice",
        "question": plain(question.question) if question else "manager_question",
        "tried": [r.action or r.stop_reason or "stopped" for r in earlier],
        "options": list(options),
    }
    revision = (
        conn.scalar(
            select(t.request.c.revision).where(
                t.request.c.project_id == case.project_id, t.request.c.id == case.request_id
            )
        )
        + 1
    )
    conn.execute(
        insert(t.manager_question).values(
            project_id=case.project_id,
            request_id=case.request_id,
            id=uuid4().hex,
            case_id=case.id,
            task_id=case.task_id,
            request_revision=revision,
            code=None if question else code or "manager_no_choice",
            payload=payload,
            created_at=at,
        )
    )
    conn.execute(
        update(t.request)
        .where(t.request.c.project_id == case.project_id, t.request.c.id == case.request_id)
        .values(status="blocked", blocked_reason="manager_question", revision=revision, updated_at=at)
    )
    append_event(
        conn,
        case.project_id,
        "manager.question",
        {"requestId": case.request_id, "code": code or "ask_owner"},
        actor_id=None,
    )
    if registry is not None:
        from aegisflow.orchestration.schedule import schedule_next

        current = conn.execute(
            select(t.request).where(
                t.request.c.project_id == case.project_id, t.request.c.id == case.request_id
            )
        ).one()
        schedule_next(conn, current, registry=registry, now=at)


def binding_matches(conn, row, *, case=None, run=None):
    case = (
        case
        if case is not None
        else conn.execute(
            select(t.manager_case).where(
                t.manager_case.c.project_id == row.project_id, t.manager_case.c.id == row.case_id
            )
        ).one()
    )
    run = (
        run
        if run is not None
        else conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.project_id == row.project_id, t.stage_run.c.id == case.stage_run_id
            )
        ).one()
    )
    return row.payload.get("binding") == {
        "caseRevision": case.revision,
        "runId": run.id,
        "runRevision": run.revision,
        "planVersion": conn.scalar(
            select(func.max(t.plan.c.version)).where(
                t.plan.c.project_id == row.project_id, t.plan.c.request_id == row.request_id
            )
        ),
    }


def close_questions(conn, project_id, request_id, reason, at):
    closed = conn.execute(
        update(t.manager_question)
        .where(
            t.manager_question.c.project_id == project_id,
            t.manager_question.c.request_id == request_id,
            t.manager_question.c.closed_at.is_(None),
        )
        .values(closed_at=at, closed_reason=reason, revision=t.manager_question.c.revision + 1)
        .returning(t.manager_question.c.id)
    ).all()
    if closed:
        append_event(
            conn,
            project_id,
            "manager.question_closed",
            {"requestId": request_id, "code": reason},
            actor_id=None,
        )


def task_window(conn, project_id, request_id, task_id):
    return conn.scalar(
        select(func.max(t.manager_question.c.answered_at)).where(
            t.manager_question.c.project_id == project_id,
            t.manager_question.c.request_id == request_id,
            t.manager_question.c.task_id.is_not_distinct_from(task_id),
        )
    )


def views(conn, rows, actor):
    from sqlalchemy import tuple_

    scopes = tuple({(row.project_id, row.request_id) for row in rows})
    keys = {
        (r.project_id, r.id): r.key
        for r in conn.execute(
            select(t.task).where(tuple_(t.task.c.project_id, t.task.c.request_id).in_(scopes))
        )
    }
    running = {}
    for run in conn.execute(
        select(t.stage_run).where(
            tuple_(t.stage_run.c.project_id, t.stage_run.c.request_id).in_(scopes),
            t.stage_run.c.status == "running",
        )
    ):
        key = keys.get((run.project_id, run.task_id))
        if key is not None:
            running.setdefault((run.project_id, run.request_id), set()).add(key)
    return tuple(
        ManagerQuestion(
            id=row.id,
            revision=row.revision,
            etag=etag_of(row.id, row.revision),
            at=row.created_at.isoformat(),
            taskKey=keys.get((row.project_id, row.task_id)),
            stuck=plain(row.payload["stuck"]),
            question=plain(row.payload["question"]),
            tried=tuple(plain(v) for v in row.payload["tried"]),
            options=tuple(
                ManagerOption(**(o | {"label": plain(o["label"]), "effect": plain(o["effect"])}))
                for o in row.payload["options"]
            ),
            stillRunning=tuple(sorted(running.get((row.project_id, row.request_id), ())))
            if row.closed_at is None
            else (),
            answered=ManagerAnswered(
                optionId=row.option_id,
                text=plain(row.answer_text) if row.answer_text else None,
                at=row.answered_at.isoformat(),
            )
            if row.answered_at
            else None,
            canAnswer=actor.kind == "owner" and row.closed_at is None,
        )
        for row in rows
    )


def view(conn, row, actor):
    return views(conn, (row,), actor)[0]


def ask_blocked_repair(conn, request, reason, at):
    from aegisflow.manager.settings import read

    if not read(conn).enabled or reason == "reconciliation_required":
        return
    case = conn.execute(
        select(t.manager_case)
        .where(
            t.manager_case.c.project_id == request.project_id,
            t.manager_case.c.request_id == request.id,
            t.manager_case.c.outcome == "pending",
            t.manager_case.c.repair_run_id.is_not(None),
        )
        .order_by(t.manager_case.c.created_at.desc(), t.manager_case.c.id.desc())
        .limit(1)
    ).first()
    if case is not None:
        open_question(conn, case, request, at, code=reason)


def ask_waiting_repair(engine, at):
    from datetime import timedelta

    from aegisflow.manager.carry_out import lock_work
    from aegisflow.manager.settings import read
    from aegisflow.orchestration.attempts import unconfirmed_runtime

    unasked = (
        ~select(t.manager_question.c.id)
        .where(
            t.manager_question.c.project_id == t.manager_case.c.project_id,
            t.manager_question.c.case_id == t.manager_case.c.id,
        )
        .exists()
    )
    with engine.connect() as conn:
        candidate = conn.execute(
            select(t.request.c.project_id, t.request.c.id)
            .where(
                t.request.c.status == "blocked",
                t.request.c.blocked_reason == "reconciliation_required",
                t.request.c.updated_at <= at - timedelta(minutes=15),
                select(t.runtime_attempt.c.attempt_id)
                .join(
                    t.attempt,
                    (t.attempt.c.project_id == t.runtime_attempt.c.project_id)
                    & (t.attempt.c.id == t.runtime_attempt.c.attempt_id),
                )
                .where(
                    t.attempt.c.project_id == t.request.c.project_id,
                    t.attempt.c.request_id == t.request.c.id,
                    t.runtime_attempt.c.closed_at.is_(None)
                    | t.runtime_attempt.c.extinction.is_distinct_from("confirmed"),
                )
                .exists(),
                select(t.manager_case.c.id)
                .where(
                    t.manager_case.c.project_id == t.request.c.project_id,
                    t.manager_case.c.request_id == t.request.c.id,
                    t.manager_case.c.outcome == "pending",
                    t.manager_case.c.repair_run_id.is_not(None),
                    unasked,
                )
                .exists(),
            )
            .order_by(t.request.c.updated_at, t.request.c.project_id, t.request.c.id)
            .limit(1)
        ).first()
    if candidate is None:
        return False
    with engine.begin() as conn:
        request = conn.execute(
            select(t.request)
            .where(
                t.request.c.project_id == candidate.project_id,
                t.request.c.id == candidate.id,
            )
            .with_for_update()
        ).one()
        if (
            not read(conn).enabled
            or request.status != "blocked"
            or request.blocked_reason != "reconciliation_required"
            or request.updated_at > at - timedelta(minutes=15)
            or not unconfirmed_runtime(conn, request.project_id, request.id)
        ):
            return False
        lock_work(conn, request)
        case = conn.execute(
            select(t.manager_case)
            .where(
                t.manager_case.c.project_id == request.project_id,
                t.manager_case.c.request_id == request.id,
                t.manager_case.c.outcome == "pending",
                t.manager_case.c.repair_run_id.is_not(None),
                unasked,
            )
            .order_by(t.manager_case.c.created_at.desc(), t.manager_case.c.id.desc())
            .with_for_update()
            .limit(1)
        ).first()
        if case is None:
            return False
        open_question(conn, case, request, at, code="reconciliation_required")
        return True
