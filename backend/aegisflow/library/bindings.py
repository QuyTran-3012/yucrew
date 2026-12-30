"""Xác nhận và ghim stack theo project."""

from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import Connection, func, insert, select, update

from aegisflow.api.project_lock import lock_project
from aegisflow.context.agent_bundle import LoadedVersion
from aegisflow.contracts.library import LibraryBinding, LibraryScope, LibraryStack
from aegisflow.db import tables as t
from aegisflow.library.loader import Code, LibraryError


class BindingError(LibraryError):
    def __init__(self, code: Code, ids: tuple[str, ...] = ()):
        super().__init__(code)
        self.ids = ids


def _binding(row: object) -> LibraryBinding:
    try:
        return LibraryBinding.model_validate(row)
    except (ValidationError, ValueError, TypeError):
        raise BindingError("invalid") from None


def current(conn: Connection, project_id: str) -> LibraryBinding | None:
    row = (
        conn.execute(
            select(t.project_library_binding).where(t.project_library_binding.c.project_id == project_id)
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return _binding({key: row[key] for key in ("scopes", "revision", "confirmed_by", "confirmed_at")})


def confirm(
    conn: Connection,
    project_id: str,
    scopes: tuple[LibraryScope, ...],
    *,
    stacks: tuple[LibraryStack, ...],
    expected_revision: int,
    actor_id: str,
    now: datetime | None = None,
) -> LibraryBinding:
    lock_project(conn, project_id)
    conn.execute(
        select(t.project_library_binding.c.project_id)
        .where(t.project_library_binding.c.project_id == project_id)
        .with_for_update()
    ).first()
    old = current(conn, project_id)
    if (old.revision if old else 0) != expected_revision:
        raise BindingError("stale")
    by_id = {stack.id: stack for stack in stacks}
    unknown = tuple(sorted({scope.stack_id for scope in scopes if scope.stack_id not in by_id}))
    if unknown:
        raise BindingError("unknown_stack", unknown)
    for scope in scopes:
        pending = [item.stack_id for item in scopes if item.path == scope.path]
        seen: set[str] = set()
        keys: set[str] = set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            if name not in by_id:
                raise BindingError("unknown_stack", (name,))
            seen.add(name)
            stack = by_id[name]
            keys.update(stack.supports)
            pending.extend(stack.requires)
        if set(scope.versions) - keys:
            raise BindingError("invalid")
    ordered = tuple(sorted(scopes, key=lambda scope: (scope.path, scope.stack_id)))
    if old and old.scopes == ordered:
        return old
    instant = now if now is not None else conn.scalar(select(func.clock_timestamp()))
    if not isinstance(instant, datetime):
        raise BindingError("invalid")
    try:
        binding = LibraryBinding(
            scopes=ordered, revision=expected_revision + 1, confirmed_by=actor_id, confirmed_at=instant
        )
    except ValidationError:
        raise BindingError("invalid") from None
    values = binding.model_dump(mode="json")
    values["confirmed_at"] = instant
    if old:
        conn.execute(
            update(t.project_library_binding)
            .where(t.project_library_binding.c.project_id == project_id)
            .values(**values)
        )
    else:
        conn.execute(insert(t.project_library_binding).values(project_id=project_id, **values))
    conn.execute(
        insert(t.audit_log).values(
            actor_id=actor_id,
            project_id=project_id,
            action="library.binding.confirm",
            detail={"scopes": len(ordered), "revision": binding.revision},
        )
    )
    return binding


def pin(conn: Connection, project_id: str, prepared: LoadedVersion | None) -> dict | None:
    if prepared is None or prepared.library is None:
        return None
    binding = current(conn, project_id)
    return binding.model_dump(mode="json") if binding else None


def pinned(conn: Connection, project_id: str, request_id: str) -> LibraryBinding | None:
    row = conn.execute(
        select(t.request.c.library_binding).where(
            t.request.c.project_id == project_id, t.request.c.id == request_id
        )
    ).first()
    if row is None or row.library_binding is None:
        return None
    return _binding(row.library_binding)
