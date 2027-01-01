"""Tạo request nháp từ nhận xét không chặn."""

from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, select
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import _latest_artifacts, lock_row, missing
from aegisflow.api.project_lock import lock_project
from aegisflow.api.requests import MAX_DESCRIPTION, MAX_TITLE, NewRequest, insert_request, repository_reason
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_pins
from aegisflow.context.agent_bundle import Bundle, LoadedVersion
from aegisflow.contracts.artifacts import Review
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Registry
from aegisflow.quality.review import follow_up_key, follow_ups

router = APIRouter()
_PATH = "/api/v1/projects/{project_id}/requests/{request_id}/follow-ups"


class Created(Contract):
    id: str
    key: str
    status: str
    draft: bool


class Item(Contract):
    key: str
    title: str
    why: str
    reviewArtifactId: str
    created: Created | None


class Listing(Contract):
    items: tuple[Item, ...]


class Body(Contract):
    pass


def _id(project_id: str, request_id: str, key: str) -> str:
    return sha256(f"{project_id}:{request_id}:{key}".encode()).hexdigest()[:32]


def _items(conn: Connection, source: Any) -> tuple[Item, ...]:
    artifact = _latest_artifacts(conn, source).get("review")
    if artifact is None:
        return ()
    review = Review.model_validate(artifact.content)
    remarks = follow_ups(review, frozenset())
    ids = [_id(source.project_id, source.id, follow_up_key(item)) for item in remarks]
    rows = conn.execute(
        select(t.request.c.id, t.request.c.key, t.request.c.status, t.request.c.draft).where(
            t.request.c.project_id == source.project_id, t.request.c.id.in_(ids)
        )
    ).all()
    created = {row.id: Created(id=row.id, key=row.key, status=row.status, draft=row.draft) for row in rows}
    return tuple(
        Item(
            key=follow_up_key(item),
            title=item.title,
            why=item.why,
            reviewArtifactId=artifact.id,
            created=created.get(target),
        )
        for item, target in zip(remarks, ids, strict=True)
    )


@router.get(_PATH, response_model=Listing)
def list_follow_ups(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> Listing:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            source = conn.execute(
                select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
            ).first()
            if source is None:
                raise missing()
            return Listing(items=_items(conn, source))


def _create(
    ctx: CommandContext,
    request_id: str,
    key: str,
    registry: Registry,
    conn: Connection,
    *,
    bundle: Bundle | None = None,
    prepared: LoadedVersion | None = None,
    data_dir: Path | None = None,
) -> Outcome:
    if prepared is not None:
        registry = prepared.registry
    # Khóa theo thứ tự chung: liên kết repo, project, rồi request.
    reason = repository_reason(conn, ctx.project_id, True)
    if reason:
        return Blocked((reason,))
    lock_project(conn, ctx.project_id)
    source = lock_row(conn, t.request, ctx.project_id, id=request_id)
    failure = check_version(request_id, source.revision, if_match=ctx.if_match, seen_revision=source.revision)
    if failure:
        return failure
    item = next((item for item in _items(conn, source) if item.key == key), None)
    if item is None:
        raise missing()
    if item.created:
        return Recorded(item.created.model_dump())
    if "\x00" in item.title or "\x00" in item.why:
        return Blocked(("invalid_text",))
    line = f"Source request: {source.key}"
    target = _id(ctx.project_id, request_id, key)
    body = NewRequest(
        title=item.title[:MAX_TITLE],
        description=item.why[: MAX_DESCRIPTION - len(line) - 1] + "\n" + line,
        # Workflow dựng từ template chỉ mở một lần, việc sau đó là thay đổi bình thường.
        workflow="small-change" if registry.workflows[source.workflow].generated else source.workflow,
        touchesUi=source.touches_ui,
        touchesBackend=source.touches_backend,
        hasApprovedBaseline=False,
        draft=True,
    )
    outcome = insert_request(
        ctx, registry, body, conn, request_id=target, bundle=bundle, prepared=prepared, data_dir=data_dir
    )
    if not isinstance(outcome, Recorded):
        return outcome
    created = next(item.created for item in _items(conn, source) if item.key == key)
    assert created is not None
    return Recorded(created.model_dump(), status=201)


@router.post(_PATH + "/{key}")
def create_follow_up(
    request_id: str, key: str, http: Request, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    bundle = http.app.state.agent_bundle
    prepared = agent_pins.prepare(http.app.state.engine, bundle)
    return run_command(
        ctx,
        "follow-up",
        f"requests/{request_id}/follow-ups/{key}",
        Body(),
        partial(
            _create,
            ctx,
            request_id,
            key,
            http.app.state.registry,
            bundle=bundle,
            prepared=prepared,
            data_dir=http.app.state.settings.data_dir,
        ),
    )
