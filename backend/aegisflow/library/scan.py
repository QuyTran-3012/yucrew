"""Quét metadata stack từ commit đã xác nhận, ngoài giao dịch."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.agent_bundle import Bundle, content_digest
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.library import LibraryStack
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer
from aegisflow.library import loader, packages
from aegisflow.library.scopes import propose_scopes


def _digest(conn: Connection, installed_version: str | None) -> str | None:
    version = pointer.active_version(conn) or installed_version
    if version is None:
        return None
    row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    if row is None or content_digest(row.content) != row.content_digest:
        raise ValueError("snapshot_invalid")
    bundle = Bundle.model_validate(row.content)
    if bundle.version != version or bundle.subject.model_dump(mode="json") != row.subject:
        raise ValueError("snapshot_invalid")
    if bundle.library_policy is None:
        return None
    return bundle.library_policy.library_digest


def effective(conn: Connection, installed_version: str | None) -> tuple[str, tuple[LibraryStack, ...]] | None:
    digest = _digest(conn, installed_version)
    if digest is None:
        return None
    release = conn.execute(select(t.library_release).where(t.library_release.c.digest == digest)).first()
    if release is None:
        raise ValueError("library_unavailable")
    content = loader.load(release, digest)
    return digest, tuple(stack.metadata for stack in content.stacks)


def next_scan(conn: Connection, digest: str, *, now: datetime | None = None) -> Any:
    r, s = t.repository_binding, t.project_library_scan
    instant = now if now is not None else func.clock_timestamp()
    return conn.execute(
        select(r, func.clock_timestamp().label("started_at"))
        .outerjoin(s, s.c.project_id == r.c.project_id)
        .where(
            r.c.archived_at.is_(None),
            r.c.status == "ready",
            r.c.remote_sha.is_not(None),
            or_(
                s.c.project_id.is_(None),
                s.c.repository_id != r.c.id,
                s.c.repository_epoch != r.c.epoch,
                s.c.base_sha != r.c.remote_sha,
                s.c.library_digest != digest,
                and_(s.c.proposal.is_not(None), ~s.c.proposal.bool_op("?")("packages")),
                and_(s.c.retry_at.is_not(None), s.c.retry_at <= instant),
            ),
        )
        .order_by(s.c.scanned_at.asc().nullsfirst(), r.c.project_id)
        .limit(1)
    ).first()


def store(
    engine: Engine,
    target: Any,
    digest: str,
    proposal: dict | None,
    error_code: str | None,
    *,
    installed_version: str | None = None,
    check_library: bool = False,
) -> bool:
    with engine.begin() as conn:
        # Khóa phiên bản đứng trước dòng repository, như mọi đường ghi khác.
        if check_library:
            pointer.lock_latest(conn)
            if _digest(conn, installed_version) != digest:
                return False
        r = t.repository_binding
        current = conn.execute(
            select(r).where(r.c.project_id == target.project_id, r.c.id == target.id).with_for_update()
        ).first()
        if (
            current is None
            or current.archived_at is not None
            or current.status != "ready"
            or current.epoch != target.epoch
            or current.remote_sha != target.remote_sha
        ):
            return False
        instant = conn.scalar(select(func.clock_timestamp()))
        if not isinstance(instant, datetime):
            raise ValueError("clock_unavailable")
        values = dict(
            project_id=target.project_id,
            repository_id=target.id,
            repository_epoch=target.epoch,
            base_sha=target.remote_sha,
            library_digest=digest,
            proposal=proposal,
            scanned_at=instant,
            error_code=error_code,
            retry_at=instant + timedelta(hours=1) if error_code else None,
        )
        stmt = insert(t.project_library_scan).values(**values)
        result = conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[t.project_library_scan.c.project_id],
                set_=values,
                where=t.project_library_scan.c.scanned_at <= target.started_at,
            ).returning(t.project_library_scan.c.project_id)
        ).first()
        return result is not None


def scan(
    engine: Engine,
    digest: str,
    stacks: tuple[LibraryStack, ...],
    *,
    data_dir: Path | None = None,
    installed_version: str | None = None,
    check_library: bool = False,
) -> bool:
    with engine.connect() as conn:
        target = next_scan(conn, digest)
    if target is None:
        return False
    proposal = None
    error = None
    try:
        if not target.clone_path:
            raise ValueError("clone_missing")
        path = Path(target.clone_path)
        if not path.is_absolute():
            if data_dir is None:
                raise ValueError("clone_missing")
            path = (data_dir / path).resolve()
            if not path.is_relative_to(data_dir.resolve()):
                raise ValueError("clone_missing")
        tree = SourceTree(path, target.remote_sha)
        result = propose_scopes(tree, stacks)
        payload = result.model_dump(mode="json")
        names = packages.existing_packages(packages.manifests(tree))
        payload["packages"] = [
            {"ecosystem": kind, "name": name}
            for kind, name in sorted(names)
            if not find_secrets(name.encode())
        ]
        if any(find_secrets(entry["path"].encode()) for entry in payload["entries"]):
            raise ValueError("unsafe_path")
        if len(json.dumps(payload, ensure_ascii=False).encode()) > 262144:
            raise ValueError("proposal_too_large")
        proposal = payload
    except Exception:
        error = "scan_failed"
    store(
        engine,
        target,
        digest,
        proposal,
        error,
        installed_version=installed_version,
        check_library=check_library,
    )
    return True
