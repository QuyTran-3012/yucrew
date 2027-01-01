"""Làm mới tối đa một repository trước khi relay chốt base."""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, func, or_, select

from aegisflow.api.decisions import change
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import CredentialRejected, credential_ref, token_file
from aegisflow.delivery.git import GitFailed
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.repositories import _retry_read, _Stopped
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.orchestration.code_graph import queue

log = logging.getLogger(__name__)
_WINDOW = timedelta(seconds=60)
_ERRORS = frozenset(
    (
        "network_failed",
        "auth_failed",
        "not_found",
        "credential_missing",
        "transport_failed",
        "remote_invalid",
        "clone_invalid",
        "git_failed",
        "refresh_failed",
        "read_required",
    )
)


def refresh_finished(binding, request, at: datetime) -> bool:
    return binding.refreshed_at is not None and binding.refreshed_at >= max(
        at - _WINDOW, request.created_at - _WINDOW
    )


def candidates(at: datetime):
    pending = (
        select(
            t.request.c.project_id,
            func.min(t.outbox.c.id).label("first_id"),
            func.max(t.request.c.created_at).label("created_at"),
        )
        .select_from(
            t.outbox.join(
                t.request,
                (t.request.c.project_id == t.outbox.c.project_id)
                & (t.request.c.id == t.outbox.c.payload["request_id"].astext),
            )
        )
        .where(
            t.request.c.base_sha.is_(None),
            t.request.c.draft.is_(False),
            t.request.c.status == "planning",
            t.outbox.c.done_at.is_(None),
            t.outbox.c.failed_at.is_(None),
            t.outbox.c.topic.in_(("request.submitted", "request.advance")),
        )
        .group_by(t.request.c.project_id)
        .subquery()
    )
    return (
        select(t.repository_binding)
        .join(pending, pending.c.project_id == t.repository_binding.c.project_id)
        .where(
            t.repository_binding.c.status == "ready",
            t.repository_binding.c.archived_at.is_(None),
            t.repository_binding.c.clone_path.is_not(None),
            or_(
                t.repository_binding.c.refreshed_at.is_(None),
                t.repository_binding.c.refreshed_at < at - _WINDOW,
                t.repository_binding.c.refreshed_at < pending.c.created_at - _WINDOW,
            ),
        )
        .order_by(pending.c.first_id, t.repository_binding.c.id)
    )


def refresh_one(
    engine: Engine,
    *,
    data_dir: Path,
    enabled: bool = True,
    stop: Callable[[], bool] = lambda: False,
    transport_for: Callable[[Path], Transport] = Transport,
    now: datetime | None = None,
) -> bool:
    if not enabled or stop():
        return False
    at = now or datetime.now(UTC)
    with engine.connect() as conn:
        rows = conn.execute(candidates(at)).all()
    for candidate in rows:
        with repository_lock(engine, candidate.id) as acquired:
            if not acquired or stop():
                continue
            with engine.connect() as conn:
                row = conn.execute(candidates(at).where(t.repository_binding.c.id == candidate.id)).first()
            if row is None:
                continue
            sha, error = None, None
            try:
                token = token_file(data_dir, credential_ref(row.project_id, row.profile_ref))
                clone = Path(row.clone_path)
                if not clone.is_absolute():
                    clone = (data_dir / clone).resolve()
                    if not clone.is_relative_to(data_dir.resolve()):
                        raise GitFailed("clone_invalid")
                if not clone.is_dir() or clone.is_symlink():
                    raise GitFailed("clone_invalid")
                transport = transport_for(token)
                sha = _retry_read(
                    partial(
                        transport.fetch,
                        clone,
                        Remote.from_identity(row.identity),
                        row.default_branch,
                        f"refs/aegisflow/remote/{row.default_branch}",
                        timeout=120,
                    ),
                    stop,
                )
                if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    raise GitFailed("refresh_failed")
            except _Stopped:
                return False
            except CredentialRejected:
                error = "credential_missing"
            except (TransportFailed, GitFailed) as exc:
                error = exc.code if exc.code in _ERRORS else "refresh_failed"
            except Exception as exc:
                log.warning("base_refresh %s", type(exc).__name__)
                error = "refresh_failed"
            if stop():
                return False
            with engine.begin() as conn:
                current = conn.execute(
                    select(t.repository_binding)
                    .where(
                        t.repository_binding.c.project_id == row.project_id,
                        t.repository_binding.c.id == row.id,
                    )
                    .with_for_update()
                ).one()
                if (
                    stop()
                    or current.status != "ready"
                    or current.archived_at is not None
                    or current.epoch != row.epoch
                ):
                    return False
                finished = now or datetime.now(UTC)
                values: dict[str, object] = {"refreshed_at": finished, "refresh_error": error}
                if error is None:
                    values.update(remote_sha=sha, remote_fetched_at=finished)
                    if sha != current.remote_sha:
                        values.update(context_stale=True)
                change(conn, t.repository_binding, current, **values)
                if error is None and sha is not None and sha != current.remote_sha:
                    queue(conn, current.project_id, current.id, sha, "base_moved")
            return True
    return False
