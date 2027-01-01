"""Đối chiếu stack với Library đã ghim, không tin nhãn do model khai."""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, select

from aegisflow.context import agent_versions
from aegisflow.contracts.artifacts import DesignStack, SystemDesign
from aegisflow.db import tables as t
from aegisflow.library.scopes import matches_versions
from aegisflow.manager.design_bundle import current_designs
from aegisflow.settings import Settings


def can_import(settings: Settings) -> bool:
    return settings.library == "bundled" and settings.library_content_import == "on"


def outside_stacks(
    design: SystemDesign | None, library: Mapping[str, Mapping[str, str]]
) -> tuple[DesignStack, ...]:
    if design is None:
        return ()
    return tuple(
        item
        for item in design.stack
        if not any(
            any(
                name.casefold() == item.name.casefold()
                and matches_versions({name: item.version}, {name: version})
                for name, version in supports.items()
            )
            for supports in library.values()
        )
    )


def for_requests(conn: Connection, rows: Sequence[Any]) -> dict[str, tuple[DesignStack, ...]]:
    """Tải theo lô để danh sách cổng không tạo N+1 truy vấn."""
    designs = current_designs(conn, tuple((row.project_id, row.id) for row in rows))
    versions = {row.agent_version for row in rows if row.agent_version is not None}
    libraries = {}
    for snapshot in conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version.in_(versions))):
        loaded = agent_versions.load_for_display(snapshot)
        libraries[snapshot.version] = {
            stack.metadata.id: stack.metadata.supports
            for stack in (loaded.library.stacks if loaded and loaded.library else ())
        }
    return {
        row.id: outside_stacks(designs.get((row.project_id, row.id)), libraries.get(row.agent_version, {}))
        for row in rows
    }


def active_choice(row: Any, digest: str) -> dict[str, Any] | None:
    choice = row.outside_stack_choice
    return choice if choice and choice.get("digest") == digest else None
