"""Tìm đoạn văn đã được cấp quyền trong kho dùng chung."""

from datetime import datetime
from typing import Literal

from sqlalchemy import Connection, or_, select

from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.sources import Source
from aegisflow.context.compiler import estimate
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.knowledge.search import Entry, rank


class Piece(Contract):
    title: str
    body: str
    kind: str
    date: datetime
    source: Source


class Result(Contract):
    pieces: tuple[Piece, ...]
    reason: Literal["no_match"] | None


def find(conn: Connection, scope: Scope, text: str, *, prefer: set[str] | None = None) -> Result:
    visible = or_(
        t.ask_library.c.project_id.in_(scope.project_ids),
        (
            t.ask_library.c.project_id.is_(None)
            & (True if scope.is_owner else t.ask_library.c.kind == "document")
        ),
    )
    rows = conn.execute(select(t.ask_library).where(t.ask_library.c.withdrawn_at.is_(None), visible))
    pieces = {}
    entries = []
    for row in rows:
        key = "library:" + row.id
        body = mask_secrets(row.body.encode()).decode("utf-8", "replace")
        title = mask_secrets(row.title.encode()).decode("utf-8", "replace")
        pieces[key] = Piece(
            title=title,
            body=body,
            kind=row.kind,
            date=row.source_at,
            source=Source(kind="document", project_id=row.project_id, source_id=row.id, digest=row.digest),
        )
        entries.append(
            Entry(
                id=key,
                version=1,
                project_id=row.project_id,
                stacks=(),
                version_range=None,
                tags=tuple(row.tags),
                title=title,
                body=body,
                digest=row.digest,
                state="approved",
            )
        )
    source, version = t.knowledge_source, t.knowledge_version
    lessons = conn.execute(
        select(version, source.c.project_id)
        .join(source, (source.c.id == version.c.source_id) & (source.c.served_version_id == version.c.id))
        .where(
            source.c.kind.in_(("lesson", "promoted")),
            source.c.revoked_at.is_(None),
            version.c.status == "published",
            or_(source.c.project_id.is_(None), source.c.project_id.in_(scope.project_ids)),
        )
    )
    for row in lessons:
        key = "knowledge:" + row.id
        body = mask_secrets(row.body.encode()).decode("utf-8", "replace")
        title = mask_secrets(row.title.encode()).decode("utf-8", "replace")
        pieces[key] = Piece(
            title=title,
            body=body,
            kind="knowledge",
            date=row.created_at,
            source=Source(kind="knowledge", project_id=row.project_id, source_id=row.id, digest=row.digest),
        )
        entries.append(
            Entry(
                id=key,
                version=row.number,
                project_id=row.project_id,
                stacks=(),
                version_range=None,
                tags=tuple(row.tags),
                title=title,
                body=body,
                digest=row.digest,
                state="approved",
            )
        )
    ranked = list(rank(tuple(entries), text, limit=len(entries), max_tokens=10**12).hits)
    # Ưu tiên chỉ trong nhóm có điểm ít nhất 90% điểm đầu nhóm.
    ordered = []
    while ranked:
        top = ranked[0].score
        group = [hit for hit in ranked if hit.score >= top * 0.9]
        ranked = ranked[len(group) :]
        ordered.extend(
            sorted(group, key=lambda hit: (pieces[hit.id].kind not in (prefer or set()), -hit.score, hit.id))
        )
    selected = []
    remaining = 2000
    for hit in ordered:
        piece = pieces[hit.id]
        title_cost = estimate(piece.title)
        if remaining <= title_cost:
            continue
        body = piece.body
        while body and estimate(piece.title + "\n" + body) > remaining:
            body = body[: max(0, len(body) - max(1, (estimate(piece.title + "\n" + body) - remaining)))]
        if not body:
            continue
        piece = piece.model_copy(update={"body": body})
        selected.append(piece)
        remaining -= estimate(piece.title + "\n" + body)
        if len(selected) == 3:
            break
    return Result(pieces=tuple(selected), reason=None if selected else "no_match")
