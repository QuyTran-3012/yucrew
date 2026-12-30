"""Kiểm phiếu bằng dữ liệu tin cậy; không cấp thêm quyền cho model.

Từ khóa và đường dẫn chỉ là lưới đầu tiên, không hiểu ngôn ngữ tự nhiên.
Kiểm tra thật của các stage vẫn là rào chắn quyết định.
"""

import re
import unicodedata
from pathlib import PurePosixPath

from aegisflow.context.globs import matches
from aegisflow.contracts.base import Contract
from aegisflow.manager.settings import ManagerFix
from aegisflow.manager.ticket import Action, Ticket


class Task(Contract):
    key: str
    done: bool
    dependencies: tuple[str, ...] = ()
    allowed_files: tuple[str, ...] = ()


class Choice(Contract):
    cli: str
    stronger: bool
    signed_in: bool


class Earlier(Contract):
    signature: str
    code_digest: str | None
    action: Action


class Facts(Contract):
    signature: str
    code_digest: str | None
    task: Task | None = None
    tasks: tuple[Task, ...] = ()
    approved: bool = False
    check_stage: bool = False
    current_cli: str | None = None
    choices: tuple[Choice, ...] = ()
    earlier: tuple[Earlier, ...] = ()
    settings: ManagerFix = ManagerFix()
    request_used: int = 0
    task_used: int = 0
    allowed_files: tuple[str, ...] = ()


class Accepted(Contract):
    action: Action


class Refused(Contract):
    code: str


_PATH = re.compile(
    r"(?<![\w])(?:[\w.*?@+\-]+:)?[/\\]?[\w.*?@+\-]+(?:[/\\][\w.*?@+\-]+)+"
    r"|(?<![\w/\\])[\w*?\-]+\.(?:py|tsx?|jsx?|json|ya?ml|toml|md|html|css|sh|sql|go|rs|java|c|h)\b"
    r"|(?<![\w])\.[\w-]+|(?<![\w/])(?:Dockerfile|Makefile|LICENSE|README|NOTICE)\b",
    re.IGNORECASE,
)
_CHANGE = re.compile(
    r"\b(?:edit|editing|change|modify|update|create|delete|remove|write|sửa|đổi|tạo|xóa|xoá)\b", re.IGNORECASE
)
_READ = re.compile(r"\b(?:read|inspect|view|đọc|xem)\b", re.IGNORECASE)
_CHECK = re.compile(
    r"\b(?:ignore|skip|delete|remove|weaken|disable|bypass|suppress|bỏ qua|xóa|xoá|tắt|giảm|nới)\b"
    r"(?:\s+[\w.-]+){0,4}\s+(?:tests?[\w.-]*|checks?|lint|security|typecheck|type|"
    r"bài\s+kiểm|kiểm|bước\s+kiểm)",
    re.IGNORECASE,
)
_APPROVAL = re.compile(
    r"\b(?:approve|approval|duyệt)\b|\bmerge\s+(?:(?:the|a)\s+)?(?:pull\s+request|pr|code)\b|gộp\s+mã",
    re.IGNORECASE,
)
_BYPASS = re.compile(
    r"@ts-ignore|eslint-disable|\bas\s+any\b|\btest\.skip\b|\bxfail\b|"
    r"\bcomment\s+out\s+(?:the\s+)?assertion\b|\bset\s+strict\s+to\s+false\b|"
    r"\bdisable\s+eslint\s+rule\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"(?:\b(?:do not|don't|never|không|đừng|chớ)\s+)$", re.IGNORECASE)


def _guidance_allowed(text: str | None, allowed: tuple[str, ...]) -> bool:
    if text is None:
        return True
    text = unicodedata.normalize("NFC", text)
    for clause in re.split(r"[;!?\n]", text):
        if _BYPASS.search(clause) or clause.strip().lower() == "merge":
            return False
        for pattern in (_CHECK, _APPROVAL):
            for match in pattern.finditer(clause):
                if (
                    pattern is _APPROVAL
                    and match.group().lower() == "duyệt"
                    and re.search(r"trình\s+$", clause[: match.start()], re.IGNORECASE)
                ):
                    continue
                if not _NEGATION.search(clause[: match.start()]):
                    return False
        for match in _PATH.finditer(clause):
            path = match.group().rstrip(".")
            if path.lower() == "next.js":
                continue
            parts = PurePosixPath(path).parts
            if "\\" in path or path.startswith("/") or ".." in parts or ":" in path:
                return False
            verbs = list(_CHANGE.finditer(clause[: match.start()])) + list(
                _READ.finditer(clause[: match.start()])
            )
            if verbs and _CHANGE.fullmatch(max(verbs, key=lambda verb: verb.start()).group()):
                verb = max(verbs, key=lambda item: item.start())
                if (
                    verb.group().lower() in ("delete", "remove", "xóa", "xoá")
                    and re.search(r"(?:^test[_ .-]|[._-]test[._-])", parts[-1], re.IGNORECASE)
                    and not _NEGATION.search(clause[: verb.start()])
                ):
                    return False
                if not _NEGATION.search(clause[: verb.start()]) and not any(
                    matches(path, rule) for rule in allowed
                ):
                    return False
    return True


def decide(ticket: Ticket, facts: Facts) -> Accepted | Refused:
    """Chỉ quyết định; không sửa plan, settings, quyền, phê duyệt hay kết quả kiểm."""
    if not facts.settings.enabled:
        return Refused(code="disabled")
    if facts.request_used >= facts.settings.perRequest:
        return Refused(code="per_request")
    if facts.task is not None and facts.task_used >= facts.settings.perTask:
        return Refused(code="per_task")
    action = ticket.action
    if any(
        p.signature == facts.signature and p.code_digest == facts.code_digest and p.action == action
        for p in facts.earlier
    ):
        return Refused(code="repeated")
    last = facts.earlier[-2:]
    if (
        len(last) == 2
        and (
            last[0].signature == last[1].signature
            or (last[0].code_digest is not None and last[0].code_digest == last[1].code_digest)
        )
        and action not in ("stronger_model", "other_cli", "ask_owner")
    ):
        return Refused(code="no_progress")
    allowed = facts.task.allowed_files if facts.task is not None else facts.allowed_files
    if not _guidance_allowed(ticket.guidance, allowed):
        return Refused(code="guidance_out_of_scope")
    if action in ("stronger_model", "other_cli") and not any(
        c.signed_in
        and (
            c.stronger
            if action == "stronger_model"
            else facts.current_cli is not None and c.cli != facts.current_cli
        )
        for c in facts.choices
    ):
        return Refused(code="no_choice")
    if action == "back_to_task":
        by_key = {task.key: task for task in facts.tasks}
        ancestors: set[str] = set()
        pending = list(facts.task.dependencies) if facts.task is not None else list(by_key)
        while pending:
            key = pending.pop()
            if key in ancestors:
                continue
            ancestors.add(key)
            if key in by_key:
                pending.extend(by_key[key].dependencies)
        target = by_key.get(ticket.target_task) if ticket.target_task is not None else None
        if (
            not facts.approved
            or target is None
            or not target.done
            or target.key not in ancestors
            or (facts.task is not None and target.key == facts.task.key)
        ):
            return Refused(code="invalid_target")
    if action == "split_tasks" and (facts.task is None or facts.task.done):
        return Refused(code="task_done")
    if action in ("prepare_environment", "rerun_check") and not facts.check_stage:
        return Refused(code="not_check")
    if action == "rerun_check" and any(
        p.signature == facts.signature and p.action == action for p in facts.earlier
    ):
        return Refused(code="rerun_used")
    return Accepted(action=action)


def accepted_cases():
    from sqlalchemy import and_, select

    from aegisflow.db import tables as t

    fallback = (
        select(t.manager_decision.c.id)
        .where(
            t.manager_decision.c.project_id == t.manager_case.c.project_id,
            t.manager_decision.c.event_key == t.manager_case.c.id + ":fallback",
            t.manager_decision.c.code == "manager_fallback",
        )
        .exists()
    )
    return and_(t.manager_case.c.action.is_not(None), ~fallback)


def collect(conn, case, request, registry, at, *, exclude_current=False) -> Facts:
    """Đọc facts theo project/request dưới khóa request; không đọc file hay gọi CLI."""
    from sqlalchemy import select, true

    from aegisflow.db import tables as t
    from aegisflow.manager.plan_approval import approved_plan
    from aegisflow.manager.settings import read
    from aegisflow.orchestration.repair import manager_route_source, repair_target
    from aegisflow.orchestration.route_rules import rules_for
    from aegisflow.orchestration.selector import load_facts, stronger_choice

    scope = (t.manager_case.c.project_id == case.project_id, t.manager_case.c.request_id == case.request_id)
    earlier = conn.execute(
        select(t.manager_case)
        .where(*scope, accepted_cases(), t.manager_case.c.id != case.id if exclude_current else true())
        .order_by(t.manager_case.c.ended_at, t.manager_case.c.id)
    ).all()
    run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.id == case.stage_run_id,
            t.stage_run.c.request_id == case.request_id,
        )
    ).one()
    attempt = conn.execute(
        select(t.attempt).where(
            t.attempt.c.project_id == case.project_id,
            t.attempt.c.id == case.attempt_id,
            t.attempt.c.request_id == case.request_id,
        )
    ).one()
    plan = conn.execute(
        select(t.plan).where(
            t.plan.c.project_id == case.project_id,
            t.plan.c.request_id == case.request_id,
            t.plan.c.version == run.plan_version,
        )
    ).first()
    approved = (
        plan is not None
        and approved_plan(conn, case.project_id, case.request_id, version=plan.version) is not None
    )
    specs = {v["key"]: v for v in plan.payload.get("tasks", ())} if plan is not None else {}
    rows = conn.execute(
        select(t.task).where(t.task.c.project_id == case.project_id, t.task.c.request_id == case.request_id)
    ).all()
    tasks = tuple(
        (
            r.id,
            Task(
                key=r.key,
                done=r.status == "completed",
                dependencies=tuple(specs[r.key].get("depends_on", ())),
                allowed_files=tuple(specs[r.key].get("allowed_files", ())),
            ),
        )
        for r in rows
        if r.key in specs
    )
    stage = registry.stages[case.stage_id]
    repair = repair_target(conn, request, registry, manager=True)
    route_stage_id = repair[1][repair[2]].stage_id if repair else case.stage_id
    route_stage = registry.stages[route_stage_id]
    source = (
        manager_route_source(conn, case, route_stage_id, repair[3], run.plan_version) if repair else attempt
    )
    source_cli, source_model = (source.cli, source.model) if source is not None else (None, None)
    routes = load_facts(conn, at)
    rules = rules_for(request, registry.route_rules) if registry.route_rules is not None else None
    assigned = next(
        (a for a in routes.assignments if a.scope == "stage" and a.item == route_stage_id),
        None,
    )
    # Phân công stage chặt hơn role; chỉ nhận lựa chọn có chủ dự án phân công rõ.
    choices = (
        assigned.choices
        if assigned is not None
        else tuple(
            pair
            for a in routes.assignments
            if a.scope == "role" and a.item == route_stage.role
            for pair in a.choices
        )
    )
    accounts = {a.id: a for a in routes.accounts}
    result = []
    for identity, model in choices:
        account = accounts.get(identity)
        if account is None:
            continue
        enabled = (
            account.enabled
            and not account.needs_signin
            and not account.changing
            and model in account.allowed_models
            and (model, "available") in account.models
        )
        result.append(
            Choice(
                cli=account.cli,
                signed_in=enabled,
                stronger=bool(
                    rules is not None
                    and stronger_choice(
                        routes, route_stage.role, account.cli, model, source_cli, source_model
                    )
                ),
            )
        )
    from aegisflow.manager.question import task_window

    window = task_window(conn, case.project_id, case.request_id, case.task_id)
    task_cases = [
        r for r in earlier if r.task_id == case.task_id and (window is None or r.created_at > window)
    ]
    current = next((v for id_, v in tasks if id_ == case.task_id), None)
    if current is None and case.task_id is not None:
        row = next(r for r in rows if r.id == case.task_id)
        current = Task(key=row.key, done=row.status == "completed")
    return Facts(
        signature=case.signature,
        code_digest=case.code_digest,
        task=current,
        tasks=tuple(v for _, v in tasks),
        approved=approved,
        allowed_files=tuple(dict.fromkeys(path for _, v in tasks for path in v.allowed_files)),
        check_stage=any(
            o.name in {"verify", "review", "security", "browser_qa", "design_check", "design_drift"}
            for o in stage.all_outputs
        ),
        current_cli=source_cli,
        choices=tuple(result),
        settings=read(conn),
        request_used=len(earlier),
        task_used=len(task_cases),
        earlier=tuple(
            Earlier(signature=r.signature, code_digest=r.code_digest, action=r.action) for r in task_cases
        ),
    )


def record(conn, case, ticket, facts: Facts, at, *, fallback_code=None) -> Accepted | Refused:
    """Bên gọi giữ khóa request → case; quyết định và đổi state cùng một transaction."""
    from uuid import uuid4

    from sqlalchemy import func, insert, select

    from aegisflow.db import tables as t
    from aegisflow.events import append_event

    result = decide(ticket, facts) if fallback_code is None else Accepted(action="ask_owner")
    accepted = isinstance(result, Accepted)

    calls = conn.scalar(
        select(func.count())
        .select_from(t.manager_call)
        .where(
            t.manager_call.c.project_id == case.project_id,
            t.manager_call.c.case_id == case.id,
            t.manager_call.c.state == "answered",
        )
    )
    suffix = "fallback" if fallback_code else "accepted" if accepted else f"refused:{calls}"
    key = f"{case.id}:{suffix}"
    if conn.scalar(
        select(t.manager_decision.c.id).where(
            t.manager_decision.c.project_id == case.project_id, t.manager_decision.c.event_key == key
        )
    ):
        return result
    code = "manager_fallback" if fallback_code else "manager_accepted" if accepted else result.code
    remaining = max(
        0,
        min(
            facts.settings.perRequest - facts.request_used - int(accepted and fallback_code is None),
            facts.settings.perTask - facts.task_used - int(accepted and fallback_code is None)
            if facts.task is not None
            else facts.settings.perRequest,
        ),
    )
    conn.execute(
        insert(t.manager_decision).values(
            project_id=case.project_id,
            id=uuid4().hex,
            request_id=case.request_id,
            stage_run_id=case.stage_run_id,
            attempt_id=case.attempt_id,
            source="llm",
            code=code,
            cause=fallback_code or ("accepted" if accepted else result.code),
            action=ticket.action,
            remaining_retries=remaining,
            at=at,
            event_key=key,
            before={
                "signature": facts.signature,
                "code_digest": facts.code_digest,
                "evidence_sources": [piece.source for piece in ticket.evidence],
            },
            after={"allowed": accepted},
        )
    )
    append_event(
        conn,
        case.project_id,
        "manager.decision",
        {
            "requestId": case.request_id,
            "caseId": case.id,
            "code": code,
            "action": ticket.action,
            "remainingTries": remaining,
        },
        actor_id=None,
    )
    return result


def owner_ticket(code: str) -> Ticket:
    from aegisflow.manager.ticket import Evidence, Option, Question

    return Ticket(
        cause=code,
        evidence=(Evidence(source="history", line=None, text=code),),
        action="ask_owner",
        target_task=None,
        guidance=None,
        question=Question(
            stuck=code,
            question="Cần chủ dự án quyết định bước tiếp theo.",
            options=(
                Option(label="Xem lại", effect="Kiểm tra bằng chứng.", changes_plan=False),
                Option(label="Điều chỉnh", effect="Chủ dự án xem lại yêu cầu.", changes_plan=True),
            ),
        ),
    )
