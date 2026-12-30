"""Version prompt và cấu hình đang dùng: đọc lịch sử."""

from datetime import datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import String, select
from sqlalchemy import cast as sql_cast

from aegisflow.api.evaluations import Reader
from aegisflow.api.paging import page
from aegisflow.api.views import View
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import pointer, store
from aegisflow.evaluation.subject import Subject

router = APIRouter(prefix="/api/v1/evaluations")
OBJECT_ID = f"evaluation-version:{pointer.SCOPE}"
Action = Literal["activate", "rollback"]


class ModelView(View):
    cli: str
    tier: str
    model: str | None


class SubjectView(View):
    version: str
    configuration: str
    prompts: str
    skills: str
    compiler: str
    extractor: str
    models: tuple[ModelView, ...]


class PointerItem(View):
    revision: int
    subject: SubjectView
    action: Action
    profile: str
    reason: str
    actorName: str
    receiptIds: tuple[str, ...]
    runIds: tuple[str, ...]
    time: datetime


class VersionView(View):
    revision: int
    active: SubjectView | None
    installed: SubjectView | None
    known: tuple[SubjectView, ...]
    history: tuple[PointerItem, ...]
    nextCursor: str | None


def _subject(value: Subject) -> SubjectView:
    return SubjectView(version=value.version, **value.model_dump())


def _saved(value: dict[str, Any]) -> SubjectView:
    return _subject(Subject.model_validate(value))


@router.get("/version", response_model=VersionView)
def version(
    http: Request,
    response: Response,
    actor: Reader,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> VersionView:
    table = t.evaluation_version
    query = (
        select(table, t.actor.c.name.label("actor_name"), sql_cast(table.c.revision, String).label("key"))
        .join(t.actor, t.actor.c.id == table.c.actor_id)
        .where(table.c.scope == pointer.SCOPE)
    )
    with http.app.state.engine.connect() as conn:
        current = pointer.latest(conn)
        known = store.known_subjects(conn)
        rows, following = page(
            conn,
            cast(Any, query),
            table.c.created_at,
            query.selected_columns.key,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
    revision = current.revision if current else 0
    response.headers["ETag"] = etag_of(OBJECT_ID, revision)
    installed = http.app.state.subject
    return VersionView(
        revision=revision,
        active=_saved(current.subject) if current else None,
        installed=_subject(installed) if installed else None,
        known=tuple(_saved(row.subject) for row in known),
        history=tuple(
            PointerItem(
                revision=row.revision,
                subject=_saved(row.subject),
                action=row.action,
                profile=row.profile,
                reason=row.reason,
                actorName=row.actor_name,
                receiptIds=tuple(row.receipt_ids),
                runIds=tuple(row.run_ids),
                time=row.created_at,
            )
            for row in rows
        ),
        nextCursor=following,
    )
