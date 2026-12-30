"""Ghi nội dung thực cấp và kiểm tra quyết định thu hồi còn hiệu lực."""

from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from sqlalchemy import Connection, select, text
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.base import Contract
from aegisflow.contracts.library import LibraryReference, revocation_blocks
from aegisflow.db import tables as t
from aegisflow.library.lifecycle import LOCK
from aegisflow.orchestration.claim import Lease, fence


class UseError(Exception):
    def __init__(
        self,
        code: Literal["missing", "stale_digest", "library_revoked", "lease_lost"],
        ids: tuple[str, ...] = (),
    ):
        self.code = code
        self.ids = ids
        super().__init__(code)


class Withheld(Contract):
    rights: tuple[str, ...]
    outdated: tuple[str, ...]
    lagging: tuple[str, ...]


def _shared(conn: Connection) -> None:
    conn.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": LOCK})


def withheld(
    conn: Connection, project_id: str, request_id: str, attempt_id: str, release_digest: str
) -> Withheld:
    _shared(conn)
    context = conn.execute(
        select(t.request.c.created_at, t.attempt.c.started_at)
        .join(
            t.attempt,
            (t.attempt.c.project_id == t.request.c.project_id) & (t.attempt.c.request_id == t.request.c.id),
        )
        .where(
            t.request.c.project_id == project_id, t.request.c.id == request_id, t.attempt.c.id == attempt_id
        )
    ).first()
    if context is None:
        raise UseError("missing")
    rows = conn.execute(select(t.library_item).where(t.library_item.c.release_digest == release_digest)).all()
    decisions = {row.source_digest: row for row in conn.execute(select(t.library_revocation))}
    used = set(
        conn.scalars(
            select(t.library_use.c.item_id).where(
                t.library_use.c.project_id == project_id,
                t.library_use.c.attempt_id == attempt_id,
                t.library_use.c.release_digest == release_digest,
            )
        )
    )
    rights: set[str] = set()
    outdated: set[str] = set()
    lagging: set[str] = set()
    for row in rows:
        for source in (*row.source_digests, *row.parent_digests):
            decision = decisions.get(source)
            if decision is None:
                continue
            pinned = context.created_at <= decision.created_at
            later = row.item_id not in used and context.started_at > decision.created_at
            if decision.reason == "rights":
                rights.add(row.item_id)
            elif revocation_blocks("outdated", row.kind, pinned=pinned, later_attempt=later):
                outdated.add(row.item_id)
            else:
                lagging.add(row.item_id)
    outdated -= rights
    lagging -= rights | outdated
    return Withheld(
        rights=tuple(sorted(rights)), outdated=tuple(sorted(outdated)), lagging=tuple(sorted(lagging))
    )


def give(
    conn: Connection, lease: Lease, references: Sequence[LibraryReference], *, now: datetime | None = None
) -> None:
    _shared(conn)
    digests = {ref.release_digest for ref in references}
    if len(digests) > 1:
        raise UseError("missing")
    if digests:
        digest = next(iter(digests))
        if (
            conn.scalar(
                select(t.library_release.c.digest).where(
                    t.library_release.c.digest == digest, t.library_release.c.state == "approved"
                )
            )
            is None
        ):
            raise UseError("missing")
        found = {
            row.item_id: row
            for row in conn.execute(select(t.library_item).where(t.library_item.c.release_digest == digest))
        }
        if any(ref.item_id not in found or found[ref.item_id].kind != ref.kind for ref in references):
            raise UseError("missing")
        stale = tuple(
            sorted({ref.item_id for ref in references if found[ref.item_id].item_digest != ref.item_digest})
        )
        if stale:
            raise UseError("stale_digest", stale)
        try:
            denied = withheld(conn, lease.project_id, lease.request_id, lease.attempt_id, digest)
        except UseError as error:
            raise UseError("lease_lost") from error
        blocked = tuple(
            sorted({ref.item_id for ref in references} & (set(denied.rights) | set(denied.outdated)))
        )
        if blocked:
            raise UseError("library_revoked", blocked)
    if fence(conn, lease, now=now) is None:
        raise UseError("lease_lost")
    for ref in references:
        conn.execute(
            insert(t.library_use)
            .values(
                project_id=lease.project_id,
                attempt_id=lease.attempt_id,
                release_digest=ref.release_digest,
                item_id=ref.item_id,
                item_digest=ref.item_digest,
            )
            .on_conflict_do_nothing()
        )


def verify_live(conn: Connection, lease: Lease, *, now: datetime | None = None) -> None:
    _shared(conn)
    releases = conn.scalars(
        select(t.library_use.c.release_digest)
        .where(t.library_use.c.project_id == lease.project_id, t.library_use.c.attempt_id == lease.attempt_id)
        .distinct()
    ).all()
    for digest in releases:
        try:
            denied = withheld(conn, lease.project_id, lease.request_id, lease.attempt_id, digest)
        except UseError as error:
            raise UseError("lease_lost") from error
        used = set(
            conn.scalars(
                select(t.library_use.c.item_id).where(
                    t.library_use.c.project_id == lease.project_id,
                    t.library_use.c.attempt_id == lease.attempt_id,
                    t.library_use.c.release_digest == digest,
                )
            )
        )
        blocked = tuple(sorted(used & set(denied.rights)))
        if blocked:
            raise UseError("library_revoked", blocked)
    if fence(conn, lease, now=now) is None:
        raise UseError("lease_lost")
