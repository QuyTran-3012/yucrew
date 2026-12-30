"""Nhập và duyệt nội dung; API tương lai quyết định quyền gọi."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, func, insert, select, text, update

from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.db import tables as t
from aegisflow.library.loader import (
    Code,
    ItemReference,
    LibraryError,
    parse,
    read_library,
    references,
    source_pairs,
)
from aegisflow.library.receipts import verify

LOCK = 70410022


class Candidate(Contract):
    files: FrozenMap[str, str]
    digest: str
    references: tuple[ItemReference, ...]
    receipts: FrozenMap[str, str]
    unproven: tuple[str, ...]
    receipt_digest: str
    pairs: tuple[tuple[str, str], ...] = ()


class Release(Contract):
    digest: str
    version: str
    state: str
    revision: int
    unproven: tuple[str, ...] = ()
    rights: tuple[str, ...] = ()
    outdated: tuple[str, ...] = ()


class LifecycleError(LibraryError):
    def __init__(self, code: Code, ids: tuple[str, ...] = ()) -> None:
        super().__init__(code)
        self.ids = ids


def _error(code: Code, ids: tuple[str, ...] = ()) -> LifecycleError:
    return LifecycleError(code, ids)


def _receipt(root: Path, digest: str) -> bytes:
    fd = None
    directory = None
    try:
        directory = os.open(root / "receipts", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fd = os.open(digest + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _error("receipt_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(1048577)
        if len(data) > 1048576:
            raise _error("receipt_invalid")
        return data
    except OSError:
        raise _error("receipt_missing") from None
    finally:
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)


def prepare(root: Path) -> Candidate:
    snapshot = read_library(root)
    content = parse(snapshot.files, snapshot.digest)
    refs = references(content)
    proven: dict[str, str] = {}
    unproven: list[str] = []
    failed: list[str] = []
    for stack in content.stacks:
        prefix = f"stacks/{stack.metadata.id}/"
        files = {key[len(prefix) :]: value for key, value in snapshot.files.items() if key.startswith(prefix)}
        objects: list[tuple[str, dict[str, Any]]] = []
        objects.extend(("check", json.loads(item.content)) for item in stack.checks)
        objects.extend(("case", json.loads(item.content)["case"]) for item in stack.cases)
        objects.extend(("file_template", json.loads(item.content)) for item in stack.file_templates.values())
        for kind, item in objects:
            digest = (
                item.get("receipt")
                if kind == "check"
                else (item.get("verification") or {}).get("receipt_digest")
            )
            if digest is None:
                unproven.append(item["id"])
                continue
            try:
                verify(kind, item, files, _receipt(root, digest), digest)
            except LibraryError:
                failed.append(item["id"])
            else:
                proven[item["id"]] = digest
    if failed:
        raise _error("receipt_invalid", tuple(sorted(failed)))
    ordered = dict(sorted(proven.items()))
    proof_digest = hashlib.sha256(
        json.dumps(ordered, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()
    return Candidate(
        files=snapshot.files,
        digest=snapshot.digest,
        references=refs,
        receipts=ordered,
        unproven=tuple(sorted(unproven)),
        receipt_digest=proof_digest,
        pairs=source_pairs(content),
    )


def _lock(conn: Connection) -> None:
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})


def _release(row: Any, **kwargs: Any) -> Release:
    return Release(digest=row.digest, version=row.version, state=row.state, revision=row.revision, **kwargs)


def _revoked(conn: Connection, digest: str) -> dict[str, tuple[str, ...]]:
    rows = conn.execute(
        select(
            t.library_item.c.item_id, t.library_item.c.source_digests, t.library_item.c.parent_digests
        ).where(t.library_item.c.release_digest == digest)
    ).all()
    revoked = dict(
        conn.execute(select(t.library_revocation.c.source_digest, t.library_revocation.c.reason)).all()
    )
    return {
        reason: tuple(
            sorted(
                row.item_id
                for row in rows
                if any(revoked.get(source) == reason for source in (*row.source_digests, *row.parent_digests))
            )
        )
        for reason in ("rights", "outdated")
    }


def import_release(conn: Connection, candidate: Candidate, actor: str) -> Release:
    """Nhập bản đã chuẩn bị; quyền gọi do API tương lai kiểm."""
    _lock(conn)
    row = conn.execute(
        select(t.library_release).where(t.library_release.c.digest == candidate.digest)
    ).first()
    if row is not None:
        return _release(row, unproven=candidate.unproven)
    versions = conn.scalars(select(t.library_release.c.version)).all()
    version = f"r{max((int(v[1:]) for v in versions if re.fullmatch('r[1-9][0-9]*', v)), default=0) + 1}"
    # Case và mẫu file chưa có bằng chứng không được cấp cho agent nên không chặn cả bản; check thì phải đủ.
    optional = {ref.id for ref in candidate.references if ref.kind in ("case", "file_template")}
    state = "verified" if candidate.receipts and set(candidate.unproven) <= optional else "draft"
    row = conn.execute(
        insert(t.library_release)
        .values(
            digest=candidate.digest,
            version=version,
            content={"files": dict(candidate.files)},
            state=state,
            revision=1,
            created_by=actor,
            receipt_digest=candidate.receipt_digest if candidate.receipts else None,
        )
        .returning(t.library_release)
    ).one()
    for ref in candidate.references:
        conn.execute(
            insert(t.library_item).values(
                release_digest=candidate.digest,
                item_id=ref.id,
                item_digest=ref.digest,
                kind=ref.kind,
                source_digests=list(ref.source_digests),
                parent_digests=list(ref.parent_digests),
            )
        )
    from aegisflow.library.withdrawal import inherit

    inherit(conn, candidate.pairs, actor)
    conn.execute(
        insert(t.audit_log).values(
            actor_id=actor,
            action="library.import",
            detail={
                "digest": candidate.digest,
                "items": len(candidate.references),
                "proven": len(candidate.receipts),
                "unproven": len(candidate.unproven),
            },
        )
    )
    return _release(row, unproven=candidate.unproven)


def approve(
    conn: Connection, digest: str, expected_revision: int, actor: str, *, withdrawn_items: bool = False
) -> Release:
    """Duyệt nội dung; quyền gọi do API tương lai kiểm.

    withdrawn_items: bản đi kèm vẫn được duyệt khi có mục đã thu hồi, vì use.withheld chặn từng mục đó.
    """
    _lock(conn)
    row = conn.execute(select(t.library_release).where(t.library_release.c.digest == digest)).first()
    if row is None:
        raise _error("missing")
    if row.revision != expected_revision:
        raise _error("stale")
    parse(row.content["files"], digest)
    revoked = _revoked(conn, digest)
    if not withdrawn_items and (revoked["rights"] or revoked["outdated"]):
        raise _error("library_revoked", tuple(sorted(set(revoked["rights"]) | set(revoked["outdated"]))))
    if row.state == "approved":
        return _release(row)
    if row.state != "verified":
        raise _error("not_verified")
    row = conn.execute(
        update(t.library_release)
        .where(t.library_release.c.digest == digest)
        .values(
            state="approved", revision=row.revision + 1, approved_by=actor, approved_at=func.clock_timestamp()
        )
        .returning(t.library_release)
    ).one()
    count = conn.scalar(
        select(func.count()).select_from(t.library_item).where(t.library_item.c.release_digest == digest)
    )
    conn.execute(
        insert(t.audit_log).values(
            actor_id=actor, action="library.approve", detail={"digest": digest, "items": count}
        )
    )
    return _release(row)


def released(conn: Connection, digest: str) -> Release:
    row = conn.execute(
        select(t.library_release).where(
            t.library_release.c.digest == digest, t.library_release.c.state == "approved"
        )
    ).first()
    if row is None:
        raise _error("missing")
    return _release(row, **_revoked(conn, digest))
