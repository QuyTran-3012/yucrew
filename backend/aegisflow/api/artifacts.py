"""Xuất bản artifact từ worker; router dành cho tuyến tải và liệt kê."""

import hashlib
import os
import stat
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import Field, JsonValue, ValidationError
from sqlalchemy import Connection, insert, select
from sqlalchemy.exc import IntegrityError

from aegisflow.api.artifact_routes import router as artifact_routes_router
from aegisflow.api.blobs import BlobStore, lock_blobs
from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.artifacts import (
    ARTIFACT_KINDS,
    MAX_ARTIFACT_BYTES,
    TEXT_KINDS,
    ArtifactEnvelope,
    ArtifactError,
    SystemRecord,
    SystemRef,
    parse_artifact,
)
from aegisflow.contracts.base import Contract, GitSha, Id, Sha256
from aegisflow.contracts.entities import Scope
from aegisflow.db import tables

router = APIRouter()
ArtifactRef = ArtifactEnvelope
Producer = Literal["worker"]


class ArtifactScope(Contract):
    output_dir: Path
    project_id: Id
    request_id: Id
    stage_run_id: Id
    attempt_id: Id
    task_id: Id | None
    kind: Id
    base_sha: GitSha
    head_sha: GitSha | None
    snapshot_id: Id


def _read_source(output_dir: Path, source: Path) -> bytes:
    if source.is_absolute() or not source.parts or ".." in source.parts:
        raise ArtifactError("artifact_source_invalid")
    descriptors: list[int] = []
    try:
        directory = os.open("/" if output_dir.is_absolute() else ".", os.O_RDONLY | os.O_DIRECTORY)
        descriptors.append(directory)
        # Mở cả gốc output và mọi thư mục con, không đi qua symlink.
        parts = (
            (*output_dir.parts[1:], *source.parts)
            if output_dir.is_absolute()
            else (*output_dir.parts, *source.parts)
        )
        for part in parts[:-1]:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            descriptors.append(directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        descriptors.append(fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ArtifactError("artifact_source_invalid")
        data = bytearray()
        while len(data) <= MAX_ARTIFACT_BYTES:
            chunk = os.read(fd, min(65536, MAX_ARTIFACT_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_ARTIFACT_BYTES:
                raise ArtifactError("artifact_too_large")
        after = os.fstat(fd)
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")
        if any(getattr(before, field) != getattr(after, field) for field in fields):
            raise ArtifactError("artifact_source_changed")
        return bytes(data)
    except ArtifactError:
        raise
    except (OSError, ValueError):
        raise ArtifactError("artifact_source_invalid") from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


class PreparedArtifact(Contract):
    ref: ArtifactRef
    data: bytes = Field(repr=False, exclude=True)
    content: dict[str, JsonValue] | None
    size_bytes: int
    producer: Producer
    package_check_digest: Sha256 | None = Field(default=None, exclude=True)
    current_state_check_digest: Sha256 | None = Field(default=None, exclude=True)


def prepare(store: BlobStore, scope: ArtifactScope, source: Path, producer: Producer) -> PreparedArtifact:
    if producer != "worker":
        raise ArtifactError("artifact_producer_forbidden")
    if scope.kind not in ARTIFACT_KINDS and scope.kind not in TEXT_KINDS:
        raise ArtifactError("artifact_kind_forbidden")
    data = _read_source(scope.output_dir, source)
    rules = find_secrets(data)
    if rules:
        store.quarantine(data)
        error = ArtifactError("artifact_secret_suspected")
        error.args = (f"{error.code}: {', '.join(rules)}",)
        raise error
    content = None
    if scope.kind not in TEXT_KINDS:
        content = parse_artifact(scope.kind, data).model_dump(mode="json")
    digest = store.write(data)
    try:
        ref = ArtifactRef(
            id=uuid.uuid4().hex,
            kind=scope.kind,
            schema_version=1,
            project_id=scope.project_id,
            request_id=scope.request_id,
            scope=Scope.TASK if scope.task_id is not None else Scope.REQUEST,
            task_id=scope.task_id,
            stage_run_id=scope.stage_run_id,
            attempt_id=scope.attempt_id,
            base_sha=scope.base_sha,
            head_sha=scope.head_sha,
            snapshot_id=scope.snapshot_id,
            sha256=digest,
            created_at=datetime.now(UTC),
        )
    except ValidationError:
        raise ArtifactError("invalid_artifact") from None
    return PreparedArtifact(ref=ref, data=data, content=content, size_bytes=len(data), producer=producer)


def verify_prepared(prepared: PreparedArtifact) -> None:
    """Kiểm bytes đã chuẩn bị trong RAM, không chạm kho file."""
    if (
        hashlib.sha256(prepared.data).hexdigest() != prepared.ref.sha256
        or len(prepared.data) != prepared.size_bytes
    ):
        raise ArtifactError("digest_mismatch")
    content = (
        None
        if prepared.ref.kind in TEXT_KINDS
        else parse_artifact(prepared.ref.kind, prepared.data).model_dump(mode="json")
    )
    if content != prepared.content:
        raise ArtifactError("digest_mismatch")


def insert_prepared(conn: Connection, prepared: PreparedArtifact) -> ArtifactRef:
    """Chỉ ghi tham chiếu; không đọc hoặc quét file khi giữ khóa hàng."""
    verify_prepared(prepared)
    lock_blobs(conn, shared=True)
    ref, content = prepared.ref, prepared.content
    try:
        conn.execute(
            insert(tables.artifact).values(
                **ref.model_dump(mode="python"),
                blob_sha256=ref.sha256,
                size_bytes=prepared.size_bytes,
                media_type="application/octet-stream" if content is None else "application/json",
                content=content,
                producer=prepared.producer,
            )
        )
    except IntegrityError:
        raise ArtifactError("artifact_reference_invalid") from None
    return ref


def publish(
    conn: Connection, store: BlobStore, scope: ArtifactScope, source: Path, producer: Producer
) -> ArtifactRef:
    return insert_prepared(conn, prepare(store, scope, source, producer))


def load_system_record(conn: Connection, ref: SystemRef) -> SystemRecord | None:
    row = (
        conn.execute(
            select(tables.system_record).where(
                tables.system_record.c.project_id == ref.project_id,
                tables.system_record.c.id == ref.record_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    try:
        if row["kind"] == "checkpoint":
            from aegisflow.orchestration.commit import Checkpoint

            record = Checkpoint.model_validate(row["payload"])
        else:
            record = SystemRecord.model_validate(row["payload"])
    except ValidationError:
        raise ArtifactError("system_record_mismatch") from None
    if (record.project_id, record.record_id, record.request_id, record.kind, record.producer) != (
        row["project_id"],
        row["id"],
        row["request_id"],
        row["kind"],
        row["producer"],
    ):
        raise ArtifactError("system_record_mismatch")
    return record


router.include_router(artifact_routes_router)
