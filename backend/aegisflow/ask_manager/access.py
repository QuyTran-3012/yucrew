"""Phạm vi Ask Manager lấy từ quyền thành viên hiện tại."""

from sqlalchemy import Connection, select

from aegisflow.api.errors import ApiError
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t


class Scope(Contract):
    actor_id: str
    is_owner: bool
    project_id: str | None
    project_ids: tuple[str, ...]


def resolve(conn: Connection, actor_id: str, project_id: str | None) -> Scope:
    kind = (
        conn.scalar(select(t.actor.c.kind).where(t.actor.c.id == actor_id))
        if "\x00" not in actor_id
        else None
    )
    ids = (
        tuple(
            conn.scalars(
                select(t.project_member.c.project_id)
                .where(t.project_member.c.actor_id == actor_id)
                .order_by(t.project_member.c.project_id)
            )
        )
        if kind
        else ()
    )
    if kind is None or (project_id is not None and project_id not in ids):
        raise ApiError(404, "not_found", "Not found")
    return Scope(
        actor_id=actor_id,
        is_owner=kind == "owner",
        project_id=project_id,
        project_ids=(project_id,) if project_id is not None else ids,
    )


def require_owner(scope: Scope) -> None:
    if not scope.is_owner:
        raise ApiError(403, "forbidden", "Forbidden")


def still_allowed(conn: Connection, actor_id: str, project_ids: tuple[str, ...]) -> bool:
    if "\x00" in actor_id or any("\x00" in p for p in project_ids):
        return False
    return set(project_ids) <= set(
        conn.scalars(select(t.project_member.c.project_id).where(t.project_member.c.actor_id == actor_id))
    )
