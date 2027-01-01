"""Các cổng trước khi tạo container và sổ attempt."""

import os
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection

from aegisflow.db.tables import (
    runtime_account,
    runtime_account_save_intent,
    runtime_attempt,
    runtime_profile,
    service_state,
)
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.settings import Settings
from aegisflow.usage.parser import supports

if TYPE_CHECKING:
    from aegisflow.execution.adapter import PinnedRoute


def profile_reasons(profile, *, paused: bool = False) -> tuple[str, ...]:
    reasons = []
    if paused:
        reasons.append("service_paused")
    if (
        profile is None
        or profile["report"] is None
        or profile["report_digest"] is None
        or profile["certified_at"] is None
    ):
        reasons.append("not_certified")
    if profile is not None and profile["status"] == "disabled":
        reasons.append("disabled")
    elif profile is not None and profile["status"] != "enabled":
        reasons.append("not_enabled")
    return tuple(reasons)


def may_spawn(
    conn: Connection,
    settings: Settings,
    profile_id: str,
    account_id: str | None,
    binary: BinaryIdentity,
    *,
    pinned: bool = False,
    profile_observer: Callable | None = None,
) -> str | None:
    if conn.scalar(select(service_state.c.paused).where(service_state.c.singleton.is_(True))):
        return "service_paused"
    if (
        settings.key_file is None
        or not settings.key_file.is_file()
        or not os.access(settings.key_file, os.R_OK)
    ):
        return "config_key_missing"
    profile = (
        conn.execute(select(runtime_profile).where(runtime_profile.c.id == profile_id))
        .mappings()
        .one_or_none()
    )
    if profile is None:
        return "profile_unknown"
    if profile_observer is not None:
        try:
            profile_observer(profile)
        except Exception:
            pass
    reasons = profile_reasons(profile)
    if reasons:
        return "profile_" + reasons[0]
    if binary.sha256 != profile["binary_sha256"]:
        return "binary_changed"
    if binary.version != profile["cli_version"]:
        return "version_changed"
    if not supports(f"{profile['cli']}/{profile['cli_version']}"):
        return "cli_version_unknown"
    account = conn.execute(
        select(runtime_account.c.status, runtime_account.c.provider).where(runtime_account.c.id == account_id)
    ).one_or_none()
    if account is None:
        return "account_missing"
    expected_provider = {"claude-linux": "anthropic", "codex-linux": "openai"}.get(profile_id)
    if expected_provider is not None and account.provider != expected_provider:
        return "account_wrong_provider"
    if account.status != "active":
        return "account_revoked"
    # Attempt ghim giữ credential cũ; Save đợi attempt kết thúc trước khi ghi file.
    if not pinned and (
        conn.scalar(
            select(runtime_account_save_intent.c.id)
            .where(
                runtime_account_save_intent.c.target_account_id == account_id,
                runtime_account_save_intent.c.state.in_(("intended", "file_written")),
            )
            .limit(1)
        )
        is not None
    ):
        return "account_changing"
    return None


def account_lock(conn: Connection, account_id: str) -> bool:
    return bool(conn.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(account_id, 0)))))


def open_attempt(
    conn: Connection,
    project: str,
    attempt: str,
    profile_id: str,
    account_id: str | None,
    account_epoch: int | None,
    container_name: str,
    route: "PinnedRoute | None" = None,
) -> None:
    conn.execute(
        insert(runtime_attempt).values(
            project_id=project,
            attempt_id=attempt,
            profile_id=profile_id,
            account_id=account_id,
            account_epoch=account_epoch,
            container_name=container_name,
            **(
                {
                    "cli": route.cli,
                    "model": route.model,
                    "route_reason": route.reason,
                    "route_rule_version": route.rule_version,
                }
                if route
                else {}
            ),
        )
    )


def record_container(
    conn: Connection, project: str, attempt: str, container_id: str, started_at: datetime
) -> None:
    row = _open_attempt(conn, project, attempt)
    if row["closed_at"] is None:
        conn.execute(
            update(runtime_attempt)
            .where(runtime_attempt.c.project_id == project, runtime_attempt.c.attempt_id == attempt)
            .values(container_id=container_id, container_started_at=started_at)
        )


def record_ack(conn: Connection, project: str, attempt: str, seq: int) -> None:
    _open_attempt(conn, project, attempt)
    conn.execute(
        update(runtime_attempt)
        .where(runtime_attempt.c.project_id == project, runtime_attempt.c.attempt_id == attempt)
        .values(ack_seq=func.greatest(runtime_attempt.c.ack_seq, seq))
    )


def close_attempt(
    conn: Connection, project: str, attempt: str, extinction: str, exit_code: int | None
) -> None:
    row = _open_attempt(conn, project, attempt)
    if row["closed_at"] is not None:
        return
    conn.execute(
        update(runtime_attempt)
        .where(runtime_attempt.c.project_id == project, runtime_attempt.c.attempt_id == attempt)
        .values(
            extinction=extinction,
            exit_code=exit_code,
            closed_at=func.now() if extinction == "confirmed" else None,
        )
    )


def _open_attempt(conn: Connection, project: str, attempt: str) -> dict[str, object]:
    row = (
        conn.execute(
            select(runtime_attempt)
            .where(runtime_attempt.c.project_id == project, runtime_attempt.c.attempt_id == attempt)
            .with_for_update()
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError("runtime attempt not found")
    return dict(row)
