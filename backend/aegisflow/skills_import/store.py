"""Lưu lượt tìm và lease của worker."""

from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import Boolean, Connection, delete, func, insert, literal_column, select, text, update

from aegisflow.api.blobs import BlobStore, lock_blobs
from aegisflow.db.engine import etag_of
from aegisflow.db.tables import skill_search as s
from aegisflow.skills_import.unpack import SourceFile, _canonical, _path

_LOCK = 0x4145474953534B49
_ACTIVE = ("fetching", "reading")
_COMMUNITY_RUNNING = s.c.community["state"].astext == "running"
_PENDING_DELIVERY = literal_column(
    "EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(skill_search.deliveries, '[]'::jsonb)) "
    "AS d WHERE d->>'state' = 'queued')",
    Boolean,
)


def _row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    result["etag"] = etag_of(result["id"], result["revision"])
    return result


def get(db: Connection, search_id: str) -> dict[str, Any] | None:
    return _row(db.execute(select(s).where(s.c.id == search_id)).mappings().first())


def list_searches(db: Connection, limit: int = 50) -> tuple[dict[str, Any], ...]:
    rows = db.execute(select(s).order_by(s.c.created_at.desc(), s.c.id.desc()).limit(limit)).mappings()
    return tuple(dict(row) | {"etag": etag_of(row["id"], row["revision"])} for row in rows)


def retention(db: Connection, now: datetime) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK})
    db.execute(
        delete(s).where(
            s.c.created_at < now - timedelta(days=30),
            ~s.c.state.in_(_ACTIVE),
            ~_PENDING_DELIVERY,
            ~_COMMUNITY_RUNNING,
        )
    )
    count = db.scalar(select(func.count()).select_from(s)) or 0
    excess = (
        select(s.c.id)
        .where(~s.c.state.in_(_ACTIVE), ~_PENDING_DELIVERY, ~_COMMUNITY_RUNNING)
        .order_by(s.c.created_at, s.c.id)
        .limit(max(0, count - 50))
    )
    db.execute(delete(s).where(s.c.id.in_(excess)))


def create(
    db: Connection, search_id: str, input_data: dict[str, Any], created_by: str, now: datetime
) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK})
    db.execute(
        insert(s).values(
            id=search_id,
            input=input_data,
            candidates=[],
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
    )
    retention(db, now)


def claim(db: Connection, owner: str, now: datetime, lease: timedelta) -> dict[str, Any] | None:
    if lease <= timedelta(0):
        raise ValueError("invalid lease")
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _LOCK}):
        return None
    active = (
        db.execute(select(s).where(s.c.state.in_(_ACTIVE)).with_for_update(skip_locked=True))
        .mappings()
        .first()
    )
    if active is not None:
        if active["claim_expires_at"] is not None and active["claim_expires_at"] > now:
            return None
        if active["claim_count"] >= 2:
            db.execute(
                update(s)
                .where(s.c.id == active["id"])
                .values(
                    state="failed",
                    code="network_error",
                    claim_owner=None,
                    claim_expires_at=None,
                    updated_at=now,
                    revision=s.c.revision + 1,
                )
            )
            return None
        row = active
    else:
        if db.scalar(select(s.c.id).where(s.c.state.in_(_ACTIVE)).limit(1)) is not None:
            return None
        row = (
            db.execute(
                select(s)
                .where(s.c.state == "queued")
                .order_by(s.c.created_at, s.c.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            .mappings()
            .first()
        )
    if row is None:
        return None
    return _row(
        db.execute(
            update(s)
            .where(s.c.id == row["id"])
            .values(
                state="reading" if row["reading_candidate"] is not None else "fetching",
                claim_owner=owner,
                claim_expires_at=now + lease,
                claim_count=s.c.claim_count + 1,
                updated_at=now,
                revision=s.c.revision + 1,
            )
            .returning(s)
        )
        .mappings()
        .one()
    )


def claim_delivery(db: Connection, owner: str, now: datetime, lease: timedelta) -> dict[str, Any] | None:
    row = (
        db.execute(
            select(s)
            .where(
                s.c.state == "ready",
                _PENDING_DELIVERY,
                (s.c.claim_expires_at.is_(None) | (s.c.claim_expires_at <= now)),
            )
            .order_by(s.c.updated_at, s.c.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return _row(
        db.execute(
            update(s)
            .where(s.c.id == row["id"])
            .values(claim_owner=owner, claim_expires_at=now + lease, claim_count=s.c.claim_count + 1)
            .returning(s)
        )
        .mappings()
        .one()
    )


def owned_delivery(search_id: str, owner: str, now: datetime, fence: int) -> Any:
    return (
        (s.c.id == search_id)
        & (s.c.state == "ready")
        & (s.c.claim_owner == owner)
        & (s.c.claim_count == fence)
        & (s.c.claim_expires_at > now)
    )


def _owned(search_id: str, owner: str, now: datetime, fence: int) -> Any:
    return (
        (s.c.id == search_id)
        & (s.c.claim_owner == owner)
        & (s.c.claim_count == fence)
        & (s.c.claim_expires_at > now)
        & s.c.state.in_(_ACTIVE)
    )


def renew(db: Connection, search_id: str, owner: str, now: datetime, lease: timedelta, fence: int) -> bool:
    if lease <= timedelta(0):
        raise ValueError("invalid lease")
    return bool(
        db.execute(
            update(s)
            .where(_owned(search_id, owner, now, fence))
            .values(claim_expires_at=now + lease, updated_at=now)
            .returning(s.c.id)
        ).first()
    )


def set_candidates(
    db: Connection,
    blobs: BlobStore,
    search_id: str,
    owner: str,
    now: datetime,
    candidates: list[tuple[dict[str, Any], tuple[SourceFile, ...]]],
    fence: int,
) -> bool:
    lock_blobs(db, shared=True)
    row = db.execute(select(s.c.id).where(_owned(search_id, owner, now, fence)).with_for_update()).first()
    if row is None:
        return False
    values = []
    for candidate, files in candidates:
        ordered = tuple(sorted(files, key=lambda item: item.path))
        paths = ["/".join(_path(item.path)).casefold() for item in ordered]
        if (
            len(paths) != len(set(paths))
            or len(files) > 200
            or sum(len(item.data) for item in files) > 5 * 1024 * 1024
        ):
            raise ValueError("invalid candidate files")
        values.append(candidate | {"digest": blobs.write(_canonical(ordered))})
    db.execute(
        update(s)
        .where(s.c.id == search_id)
        .values(candidates=values, updated_at=now, revision=s.c.revision + 1)
    )
    return True


def finish(db: Connection, search_id: str, owner: str, now: datetime, fence: int) -> bool:
    return _end(db, search_id, owner, now, "ready", None, fence)


def fail(db: Connection, search_id: str, owner: str, now: datetime, code: str, fence: int) -> bool:
    return _end(db, search_id, owner, now, "failed", code, fence)


def _end(
    db: Connection, search_id: str, owner: str, now: datetime, state: str, code: str | None, fence: int
) -> bool:
    return bool(
        db.execute(
            update(s)
            .where(_owned(search_id, owner, now, fence))
            .values(
                state=state,
                code=code,
                claim_owner=None,
                claim_expires_at=None,
                updated_at=now,
                revision=s.c.revision + 1,
            )
            .returning(s.c.id)
        ).first()
    )


def cancel(db: Connection, search_id: str, revision: int, now: datetime) -> bool:
    return bool(
        db.execute(
            update(s)
            .where(s.c.id == search_id, s.c.revision == revision, s.c.state.in_(("queued", *_ACTIVE)))
            .values(
                state="cancelled",
                code="cancelled",
                claim_owner=None,
                claim_expires_at=None,
                updated_at=now,
                revision=s.c.revision + 1,
            )
            .returning(s.c.id)
        ).first()
    )


def request_read(db: Connection, search_id: str, candidate_id: str, revision: int, now: datetime) -> bool:
    row = db.execute(select(s.c.candidates).where(s.c.id == search_id).with_for_update()).first()
    if row is None or not any(c.get("id") == candidate_id for c in row.candidates):
        return False
    return bool(
        db.execute(
            update(s)
            .where(
                s.c.id == search_id,
                s.c.revision == revision,
                s.c.state.in_(("ready", "failed")),
                ~_PENDING_DELIVERY,
            )
            .values(
                state="queued",
                community={"state": "idle", "code": None, "items": []},
                community_owner=None,
                community_expires_at=None,
                reading_candidate=candidate_id,
                reading_key=uuid4().hex,
                claim_count=0,
                code=None,
                ticket=None,
                account_label=None,
                model=None,
                updated_at=now,
                revision=s.c.revision + 1,
            )
            .returning(s.c.id)
        ).first()
    )


def wait_read(db: Connection, search_id: str, owner: str, now: datetime, fence: int) -> bool:
    # Chủ lease phải duy nhất mỗi lần claim khi trả lại lượt bận.
    return bool(
        db.execute(
            update(s)
            .where(_owned(search_id, owner, now, fence))
            .values(
                state="queued",
                claim_count=s.c.claim_count - 1,
                claim_owner=None,
                claim_expires_at=None,
                updated_at=now,
                revision=s.c.revision + 1,
            )
            .returning(s.c.id)
        ).first()
    )
