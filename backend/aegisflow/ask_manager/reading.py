"""Đọc lịch sử sau khi kiểm quyền và nguồn hiện tại."""

from collections import defaultdict
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import func, select, true

from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.ask_manager import column_labels
from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.labels import label
from aegisflow.ask_manager.output import Finding, Open, StoredAnswer
from aegisflow.ask_manager.sources import Source, unavailable
from aegisflow.db import tables as t


def _visible(conn, actor_id, rows):
    ids = tuple(r.id for r in rows)
    if not ids:
        return {}, {}
    scope = resolve(conn, actor_id, None)
    projects = defaultdict(set)
    sources = defaultdict(list)
    for r in conn.execute(
        select(t.ask_question_project).where(t.ask_question_project.c.question_id.in_(ids))
    ):
        projects[r.question_id].add(r.project_id)
    for r in conn.execute(select(t.ask_source).where(t.ask_source.c.question_id.in_(ids))):
        sources[r.question_id].append(Source(**{k: r._mapping[k] for k in Source.model_fields}))
    all_sources = tuple(sorted({s for group in sources.values() for s in group}))
    blocked = set(unavailable(conn, actor_id, all_sources))
    allowed = set(scope.project_ids)
    hidden = {i: not projects[i] <= allowed or any(s in blocked for s in sources[i]) for i in ids}
    return hidden, sources


def conversations(conn, actor_id, project_id, cursor):
    scope = resolve(conn, actor_id, None)
    c, q = t.ask_conversation, t.ask_question
    last = (
        select(q.c.state)
        .where(q.c.conversation_id == c.c.id)
        .order_by(q.c.position.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = (
        select(
            c.c.id,
            c.c.project_id,
            c.c.screen,
            c.c.created_at,
            c.c.updated_at,
            t.project.c.name,
            last.label("state"),
        )
        .outerjoin(t.project, t.project.c.id == c.c.project_id)
        .where(
            c.c.actor_id == actor_id,
            c.c.expires_at > func.now(),
            (c.c.project_id.is_(None) | c.c.project_id.in_(scope.project_ids)),
        )
    )
    if project_id is not None:
        stmt = stmt.where(c.c.project_id == project_id)
    rows, next_cursor = page(
        conn, cast(Any, stmt), c.c.updated_at, c.c.id, cursor=cursor, limit=20, descending=True
    )
    ids = tuple(r.id for r in rows)
    first = (
        list(
            conn.execute(
                select(q.c.id, q.c.conversation_id).where(q.c.conversation_id.in_(ids), q.c.position == 1)
            )
        )
        if ids
        else []
    )
    hidden, _ = _visible(conn, actor_id, first)
    safe_ids = tuple(r.conversation_id for r in first if not hidden[r.id])
    titles = (
        dict(conn.execute(select(c.c.id, c.c.title).where(c.c.id.in_(safe_ids))).all()) if safe_ids else {}
    )
    return {
        "items": [
            dict(
                id=r.id,
                title=titles.get(r.id),
                projectId=r.project_id,
                projectName=r.name,
                screen=r.screen,
                createdAt=r.created_at,
                updatedAt=r.updated_at,
                state=r.state,
            )
            for r in rows
        ],
        "nextCursor": next_cursor,
    }


def conversation(conn, actor_id, identity, question_id=None):
    c, q = t.ask_conversation, t.ask_question
    scope = resolve(conn, actor_id, None)
    row = (
        conn.execute(
            select(c.c.id, c.c.project_id, c.c.screen, c.c.created_at, c.c.updated_at, t.project.c.name)
            .outerjoin(t.project, t.project.c.id == c.c.project_id)
            .where(c.c.id == identity, c.c.actor_id == actor_id, c.c.expires_at > func.now())
        ).first()
        if "\x00" not in identity
        else None
    )
    if row is None or (row.project_id is not None and row.project_id not in scope.project_ids):
        raise ApiError(404, "not_found", "Not found")
    # Trạng thái và câu trả lời đọc cùng một lệnh, nguồn đọc sau: worker lưu xen giữa thì nguồn
    # chỉ có thể nhiều hơn, câu vừa trả lời xong không bị coi là thiếu nguồn.
    rows = list(
        conn.execute(
            select(
                q.c.id,
                q.c.position,
                q.c.kind,
                q.c.language,
                q.c.state,
                q.c.reason,
                q.c.created_at,
                q.c.ended_at,
                q.c.model,
                q.c.as_of,
                q.c.reused_from,
                q.c.text,
                q.c.answer,
            )
            .where(
                q.c.conversation_id == identity, q.c.id == question_id if question_id is not None else true()
            )
            .order_by(q.c.position)
        )
    )
    hidden, sources = _visible(conn, actor_id, rows)
    safe = tuple(r.id for r in rows if not hidden[r.id])
    content = {r.id: r for r in rows if not hidden[r.id]}
    calls = (
        {
            r.question_id: (None if r.pending else r.total)
            for r in conn.execute(
                select(
                    t.ask_call.c.question_id,
                    func.sum(t.ask_call.c.spent_tokens).label("total"),
                    func.bool_or(t.ask_call.c.status != "settled").label("pending"),
                )
                .where(t.ask_call.c.question_id.in_(tuple(r.id for r in rows)))
                .group_by(t.ask_call.c.question_id)
            )
        }
        if rows
        else {}
    )
    all_sources = tuple(sorted({s for i in safe for s in sources[i]}))
    labels = {(v.kind, v.project_id, v.source_id): v for v in label(conn, all_sources)}
    result = []
    for r in rows:
        answer = None
        unreadable = False
        if not hidden[r.id] and content[r.id].answer is not None:
            try:
                stored = StoredAnswer.model_validate(content[r.id].answer)
                if not set(stored.sources) <= set(sources[r.id]) or any(
                    not set(item.sources) <= set(sources[r.id]) for item in stored.results
                ):
                    raise ValueError("missing sources")
                if not set(stored.refs.values()) <= set(stored.sources):
                    raise ValueError("missing sources")
                positions = {source: i for i, source in enumerate(stored.sources)}
                routes = {
                    "requests": "/requests",
                    "run": "/runs",
                    "manager": "/manager",
                    "fleet": "/fleet",
                    "registry": "/workspace/agents",
                    "cost": "/cost",
                    "accounts": "/workspace/runtime",
                    "audit": "/admin/audit",
                }

                def block(b, stored=stored, positions=positions, routes=routes):
                    if isinstance(b, Finding):
                        return {
                            "kind": b.kind,
                            "text": b.text,
                            "sources": [
                                positions[stored.refs[ref]]
                                for ref in b.refs
                                if ref in stored.refs and stored.refs[ref] in positions
                            ],
                        }
                    if isinstance(b, Open):
                        source = stored.refs.get(b.ref) if b.ref else None
                        item = (
                            labels.get((source.kind, source.project_id, source.source_id)) if source else None
                        )
                        return (
                            {"kind": "open", "route": item.route if item else None}
                            if b.ref
                            else {"kind": "open", "route": routes[b.screen]}
                        )
                    return b.model_dump(mode="json")

                answer = {
                    "blocks": [block(b) for b in stored.blocks],
                    "results": [
                        x.model_dump(mode="json", exclude={"sources", "as_of"})
                        | {"asOf": x.as_of, "labels": column_labels.labels(x.columns, r.language)}
                        for x in stored.results
                    ],
                    "noSource": stored.no_source,
                    "asOf": r.as_of,
                    "sources": [
                        dict(
                            kind=s.kind,
                            title=v.title if v else None,
                            requestKey=v.request_key if v else None,
                            runNumber=v.run_no if v else None,
                            route=v.route if v else None,
                        )
                        for s in stored.sources
                        for v in [labels.get((s.kind, s.project_id, s.source_id))]
                    ],
                }
            except (ValidationError, ValueError):
                unreadable = True
        hide = hidden[r.id] or unreadable
        reused = r.state == "done" and r.reused_from is not None
        result.append(
            dict(
                id=r.id,
                position=r.position,
                kind=r.kind,
                language=r.language,
                state=r.state,
                reason="unreadable" if unreadable else None if hide else r.reason,
                createdAt=r.created_at,
                endedAt=r.ended_at,
                model=None if hide else r.model,
                tokens=0 if reused else calls.get(r.id),
                reusedAt=r.as_of if reused and not hide else None,  # giờ của câu gốc
                hidden=hide,
                text=None if hide else content[r.id].text,
                answer=None if hide else answer,
            )
        )
    title = (
        conn.scalar(select(c.c.title).where(c.c.id == identity))
        if not result or not result[0]["hidden"]
        else None
    )
    return dict(
        id=row.id,
        title=title,
        projectId=row.project_id,
        projectName=row.name,
        screen=row.screen,
        createdAt=row.created_at,
        updatedAt=row.updated_at,
        questions=result,
    )


def question(conn, actor_id, question_id):
    if "\x00" in question_id:
        raise ApiError(404, "not_found", "Not found")
    identity = conn.scalar(select(t.ask_question.c.conversation_id).where(t.ask_question.c.id == question_id))
    if identity is None:
        raise ApiError(404, "not_found", "Not found")
    rows = conversation(conn, actor_id, identity, question_id)["questions"]
    if not rows:
        raise ApiError(404, "not_found", "Not found")
    return rows[0]


def hidden_questions(conn, actor_id: str, question_ids: tuple[str, ...]) -> dict[str, bool]:
    """Dùng chung phép kiểm hiện tại cho nháp và bước duyệt Registry."""
    rows = tuple(conn.execute(select(t.ask_question.c.id).where(t.ask_question.c.id.in_(question_ids))))
    hidden, _ = _visible(conn, actor_id, rows)
    return hidden
