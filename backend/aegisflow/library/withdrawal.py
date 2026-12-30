"""Thu hồi nguồn và các bản chép qua mọi bản phát hành."""

from collections.abc import Iterable
from itertools import groupby
from typing import Literal

from sqlalchemy import Connection, Engine, func, insert, select, update

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.knowledge.publish import require_owner
from aegisflow.library.lifecycle import _lock
from aegisflow.library.loader import load, source_pairs
from aegisflow.orchestration.claim import withdraw


class WithdrawalError(Exception):
    def __init__(self, code: Literal["missing", "stale", "revoked"]):
        self.code = code
        super().__init__(code)


class Prepared(Contract):
    releases: tuple[str, ...]
    pairs: tuple[tuple[str, str], ...]


class Revocation(Contract):
    source_digest: str
    reason: Literal["rights", "outdated"]
    revision: int
    items: int
    attempts: int
    copies: int


_pairs: dict[str, tuple[tuple[str, str], ...]] = {}


def closure(roots: set[str], pairs: Iterable[tuple[str, str]]) -> set[str]:
    edges = tuple(pairs)
    found = set(roots)
    while True:
        added = {child for parent, child in edges if parent in found} - found
        if not added:
            return found
        found.update(added)


def _stored(conn: Connection) -> Prepared:
    rows = conn.execute(select(t.library_release).order_by(t.library_release.c.digest)).all()
    for row in rows:
        if row.digest not in _pairs:
            _pairs[row.digest] = source_pairs(load(row, row.digest))
    return Prepared(
        releases=tuple(row.digest for row in rows),
        pairs=tuple(sorted({pair for row in rows for pair in _pairs[row.digest]})),
    )


def prepare(engine: Engine) -> Prepared:
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            return _stored(conn)


def _decide(conn: Connection, digest: str, reason: Literal["rights", "outdated"], actor_id: str) -> int:
    row = conn.execute(
        select(t.library_revocation).where(t.library_revocation.c.source_digest == digest)
    ).first()
    if row is None:
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=digest,
                reason=reason,
                revision=1,
                actor_id=actor_id,
                created_at=func.clock_timestamp(),
            )
        )
        return 1
    if row.reason == "outdated" and reason == "rights":
        conn.execute(
            update(t.library_revocation)
            .where(t.library_revocation.c.source_digest == digest)
            .values(
                reason=reason, revision=row.revision + 1, actor_id=actor_id, created_at=func.clock_timestamp()
            )
        )
        return int(row.revision + 1)
    return int(row.revision)


def revoke(
    conn: Connection,
    prepared: Prepared,
    source_digest: str,
    *,
    reason: Literal["rights", "outdated"],
    actor_id: str,
    expected_revision: int | None = None,
) -> Revocation:
    require_owner(conn, actor_id)
    _lock(conn)
    releases = tuple(conn.scalars(select(t.library_release.c.digest).order_by(t.library_release.c.digest)))
    if releases != prepared.releases:
        raise WithdrawalError("stale")
    items = conn.execute(select(t.library_item)).all()
    if not any(source_digest in (*row.source_digests, *row.parent_digests) for row in items):
        raise WithdrawalError("missing")
    previous = conn.execute(
        select(t.library_revocation).where(t.library_revocation.c.source_digest == source_digest)
    ).first()
    if (previous.revision if previous else None) != expected_revision:
        raise WithdrawalError("stale")
    if previous is not None and (previous.reason == "rights" or reason == "outdated"):
        raise WithdrawalError("revoked")
    targets = closure({source_digest}, prepared.pairs) if reason == "rights" else {source_digest}
    for target in sorted(targets):
        _decide(conn, target, reason, actor_id)
    affected = {
        (row.release_digest, row.item_id)
        for row in items
        if targets.intersection((*row.source_digests, *row.parent_digests))
    }
    attempts = withdraw_sources(conn, targets) if reason == "rights" else 0
    revision = conn.execute(
        select(t.library_revocation.c.revision).where(t.library_revocation.c.source_digest == source_digest)
    ).scalar_one()
    conn.execute(
        insert(t.audit_log).values(
            actor_id=actor_id,
            action="library.revoke",
            detail={
                "digest": source_digest,
                "reason": reason,
                "items": len(affected),
                "attempts": attempts,
                "copies": len(targets) - 1,
            },
        )
    )
    return Revocation(
        source_digest=source_digest,
        reason=reason,
        revision=revision,
        items=len(affected),
        attempts=attempts,
        copies=len(targets) - 1,
    )


def inherit(conn: Connection, pairs: Iterable[tuple[str, str]], actor_id: str) -> None:
    """Bản vừa nhập có thể cho biết một nguồn đang dùng là bản chép của nguồn đã thu hồi."""
    rights = set(
        conn.scalars(
            select(t.library_revocation.c.source_digest).where(t.library_revocation.c.reason == "rights")
        )
    )
    if closure(rights, pairs) == rights:
        return
    # Bản chép mới lộ ra lại có thể là gốc của bản chép ở những bản phát hành cũ.
    copies = closure(rights, _stored(conn).pairs) - rights
    for digest in sorted(copies):
        _decide(conn, digest, "rights", actor_id)
    withdraw_sources(conn, copies)


def withdraw_sources(conn: Connection, sources: set[str]) -> int:
    items = conn.execute(select(t.library_item)).all()
    affected = {
        (row.release_digest, row.item_id)
        for row in items
        if sources.intersection((*row.source_digests, *row.parent_digests))
    }
    rows = conn.execute(
        select(
            t.attempt.c.project_id,
            t.attempt.c.request_id,
            t.attempt.c.id,
            t.library_use.c.release_digest,
            t.library_use.c.item_id,
        )
        .join(
            t.library_use,
            (t.library_use.c.project_id == t.attempt.c.project_id)
            & (t.library_use.c.attempt_id == t.attempt.c.id),
        )
        .where(t.attempt.c.ended_at.is_(None))
        .order_by(t.attempt.c.project_id, t.attempt.c.request_id, t.attempt.c.id)
    ).all()
    attempts = [row for row in rows if (row.release_digest, row.item_id) in affected]
    for (project, request), group in groupby(attempts, key=lambda row: (row.project_id, row.request_id)):
        withdraw(conn, project, request, sorted({row.id for row in group}))
    return len({(row.project_id, row.id) for row in attempts})
