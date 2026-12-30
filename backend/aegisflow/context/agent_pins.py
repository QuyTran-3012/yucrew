"""Chuẩn bị snapshot ngoài khóa; ghim request trong giao dịch ghi."""

from contextlib import suppress
from typing import Any

from sqlalchemy import Connection, Engine, Row, select, update

from aegisflow.api.errors import ApiError
from aegisflow.context import agent_versions as versions
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, LoadedVersion
from aegisflow.db import tables as t
from aegisflow.evaluation.pointer import active_version


def prepare(engine: Engine, bundle: Bundle | None) -> LoadedVersion | None:
    if bundle is None:
        return None
    try:
        with engine.connect() as conn:
            version = versions.effective(conn, bundle)
            row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
        return versions.load(row)
    except AgentVersionError as error:
        raise ApiError(409, error.code, "Agent snapshot is unavailable") from None


def verify(conn: Connection, bundle: Bundle | None, prepared: LoadedVersion | None) -> None:
    if bundle is None:
        return
    if prepared is None or versions.effective(conn, bundle) != prepared.version:
        raise ApiError(409, "agent_version_changed", "Agent version changed; retry the command")


def for_request(engine: Engine, project_id: str, request_id: str) -> LoadedVersion | None:
    if "\x00" in request_id:
        raise ApiError(404, "not_found", "Not found")
    with engine.connect() as conn:
        version = conn.scalar(
            select(t.request.c.agent_version).where(
                t.request.c.project_id == project_id,
                t.request.c.id == request_id,
            )
        )
        if version is None:
            return None
        row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    try:
        return versions.load(row)
    except AgentVersionError as error:
        raise ApiError(409, error.code, "Agent snapshot is unavailable") from None


def legacy_effective(conn: Connection, loaded: str) -> str:
    """Chỉ dùng khi chuyển request cũ chưa có tham chiếu bất biến."""
    return active_version(conn) or loaded


def adopt(conn: Connection, request: Row[Any], effective_version: str) -> str:
    """Bên gọi giữ khóa request; không dựng snapshot hay đọc file ở đây."""
    versions_used = tuple(
        conn.scalars(
            select(t.attempt.c.subject_version).where(
                t.attempt.c.project_id == request.project_id,
                t.attempt.c.request_id == request.id,
            )
        )
    )
    recorded = {version for version in versions_used if version is not None}
    version = effective_version if not versions_used else next(iter(recorded)) if len(recorded) == 1 else None
    if (
        version is None
        or conn.scalar(
            select(t.agent_snapshot.c.version).where(
                t.agent_snapshot.c.version == version,
            )
        )
        is None
    ):
        raise AgentVersionError("agent_version_unknown")
    conn.execute(
        update(t.request)
        .where(
            t.request.c.project_id == request.project_id,
            t.request.c.id == request.id,
        )
        .values(agent_version=version)
    )
    return version


def registries(conn: Connection, rows: Any, installed: Any) -> dict[str, Any]:
    """Registry theo từng bản đã ghim. Để hiển thị: bản không nạp được thì dùng registry đang cài."""
    pins = {row.agent_version for row in rows if row.agent_version is not None}
    result = {pin: loaded.registry for pin in pins if (loaded := versions.cached(pin)) is not None}
    if missing := pins - result.keys():
        for snapshot in conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version.in_(missing))):
            with suppress(OSError):
                if (loaded := versions.load_for_display(snapshot)) is not None:
                    result[snapshot.version] = loaded.registry
    return {pin: result.get(pin, installed) for pin in pins}


def check_request_version(current: Row[Any], version: str | None) -> None:
    if current.agent_version != version:
        raise ApiError(409, "agent_version_changed", "Agent version changed; retry the command")
