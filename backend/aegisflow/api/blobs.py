"""Kho bytes bất biến và thu gom dưới khóa transaction dùng chung."""

import hashlib
import os
import re
import stat
import tempfile
from datetime import timedelta
from pathlib import Path
from time import time
from typing import Any, BinaryIO

from sqlalchemy import (
    BigInteger,
    Connection,
    Text,
    cast,
    column,
    func,
    literal,
    select,
    text,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import RowMapping

from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db.tables import agent_draft, artifact, skill_search, tool_output, ui_baseline_image

# publish và backup giữ khóa chia sẻ, chỉ bộ dọn giữ độc quyền.
BLOB_LIFECYCLE_LOCK_KEY = 0x4145474953424C4F
_DIGEST = re.compile(r"[0-9a-f]{64}")


def lock_blobs(conn: Connection, *, shared: bool) -> None:
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    conn.execute(text(f"SELECT {function}(:key)"), {"key": BLOB_LIFECYCLE_LOCK_KEY})


class BlobStore:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, sha256: str) -> Path:
        if _DIGEST.fullmatch(sha256) is None:
            raise ArtifactError("invalid_blob_digest")
        return self.root / "sha256" / sha256[:2] / sha256

    def open(self, sha256: str) -> BinaryIO:
        path = self._path(sha256)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise ArtifactError("artifact_corrupt")
            return os.fdopen(fd, "rb")
        except OSError:
            raise ArtifactError("artifact_corrupt") from None

    def verify(self, sha256: str) -> bool:
        self._path(sha256)
        try:
            with self.open(sha256) as handle:
                digest = hashlib.sha256()
                while chunk := handle.read(65536):
                    digest.update(chunk)
                return digest.hexdigest() == sha256
        except ArtifactError:
            return False

    def write(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self._path(digest)
        if path.exists() or path.is_symlink():
            if not self.verify(digest):
                raise ArtifactError("artifact_corrupt")
            try:
                os.utime(path, follow_symlinks=False)
            except OSError:
                raise ArtifactError("artifact_store_unavailable") from None
            return digest
        temporary: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            for directory in (path.parent.parent, path.parent):
                directory.chmod(0o2750)
            fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                os.fchmod(handle.fileno(), 0o440)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            raise ArtifactError("artifact_store_unavailable") from None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
        return digest

    def quarantine(self, data: bytes) -> None:
        directory = self.root / "quarantine"
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory.chmod(0o700)
            fd, _ = tempfile.mkstemp(prefix="suspected-", dir=directory)
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            raise ArtifactError("artifact_quarantine_unavailable") from None


def blob_references(conn: Connection) -> tuple[RowMapping, ...]:
    """Liệt kê mọi tham chiếu theo thứ tự ổn định, cùng dạng manifest cũ."""
    sources: tuple[tuple[Any, Any, Any], ...] = (
        (artifact, artifact.c.id, artifact.c.blob_sha256),
        (tool_output, tool_output.c.attempt_id, tool_output.c.sha256),
        (ui_baseline_image, ui_baseline_image.c.baseline_id, ui_baseline_image.c.sha256),
    )
    skills = (
        func.jsonb_each(
            func.coalesce(agent_draft.c.changes["data"]["added_skills"], cast(literal("{}"), JSONB))
        )
        .table_valued(column("key", Text), column("value", JSONB))
        .lateral("skill")
    )
    draft_refs = (
        select(
            literal(None, type_=Text).label("project_id"),
            (agent_draft.c.id + ":" + skills.c.key).label("id"),
            skills.c.value["archive_digest"].astext.label("blob_sha256"),
            literal(None, type_=BigInteger).label("size_bytes"),
        )
        .select_from(agent_draft.join(skills, true()))
        .where(agent_draft.c.state.in_(("open", "checked")))
    )
    deliveries = (
        func.jsonb_array_elements(func.coalesce(skill_search.c.deliveries, cast(literal("[]"), JSONB)))
        .table_valued(column("value", JSONB))
        .lateral("delivery")
    )
    digests = (
        func.jsonb_array_elements_text(deliveries.c.value["digests"])
        .table_valued(column("value", Text))
        .lateral("delivery_digest")
    )
    delivery_refs = (
        select(
            literal(None, type_=Text).label("project_id"),
            (skill_search.c.id + ":" + deliveries.c.value["projectId"].astext + ":" + digests.c.value).label(
                "id"
            ),
            digests.c.value.label("blob_sha256"),
            literal(None, type_=BigInteger).label("size_bytes"),
        )
        .select_from(skill_search.join(deliveries, true()).join(digests, true()))
        .where(deliveries.c.value["state"].astext == "queued")
    )
    query = union_all(
        *(
            select(
                table.c.project_id, identifier.label("id"), digest.label("blob_sha256"), table.c.size_bytes
            )
            for table, identifier, digest in sources
        ),
        draft_refs,
        delivery_refs,
    )
    return tuple(conn.execute(query.order_by("project_id", "id", "blob_sha256", "size_bytes")).mappings())


def collect_orphans(
    conn: Connection, store: BlobStore, *, older_than: timedelta = timedelta(hours=24)
) -> tuple[str, ...] | None:
    if older_than < timedelta(0):
        raise ArtifactError("invalid_collection_age")
    acquired = conn.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": BLOB_LIFECYCLE_LOCK_KEY})
    if not acquired:
        return None
    referenced = {row["blob_sha256"] for row in blob_references(conn)}
    for candidates in conn.scalars(select(skill_search.c.candidates)):
        referenced.update(
            item["digest"] for item in candidates if isinstance(item, dict) and "digest" in item
        )
    # Lượt chạy ngắn hơn nhiều so với 24 giờ, bảo vệ blob chưa kịp ghi tham chiếu.
    cutoff = time() - older_than.total_seconds()
    removed: list[str] = []
    try:
        for path in sorted((store.root / "sha256").glob("*/*")):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff:
                continue
            digest = path.name
            if digest.startswith(".tmp-"):
                path.unlink()
            elif _DIGEST.fullmatch(digest) and path.parent.name == digest[:2] and digest not in referenced:
                path.unlink()
                removed.append(digest)
    except OSError:
        raise ArtifactError("artifact_store_unavailable") from None
    return tuple(removed)
