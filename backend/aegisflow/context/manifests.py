"""Lưu phần kê ngữ cảnh, không nhận nội dung nguồn."""

from collections.abc import Iterable
from typing import Literal, Self

from pydantic import Field, model_validator
from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert

from aegisflow.context.config import Profile
from aegisflow.context.passages import KnowledgeReference
from aegisflow.context.resolver import ManifestRule, ManifestSkip, StageManifest
from aegisflow.context.skills import repo_skill_path
from aegisflow.contracts.base import Contract, Counter, GitSha, Sha256
from aegisflow.contracts.library import LibraryKind, LibraryScope
from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, fence
from aegisflow.orchestration.commit import LeaseLost


class SkillReference(Contract):
    id: str
    source: str
    sha256: Sha256
    reason: str


class ScriptReference(Contract):
    id: str
    sha256: Sha256
    profile: str


class LibraryManifestReference(Contract):
    release_digest: Sha256
    item_id: str
    item_digest: Sha256
    kind: LibraryKind
    scopes: tuple[LibraryScope, ...]
    tokens: Counter
    outdated: bool = Field(default=False, exclude_if=lambda value: not value)


class LibraryManifestOmission(Contract):
    id: str
    reason: str
    scopes: tuple[LibraryScope, ...]


class ManifestMetadata(Contract):
    stage_id: str
    digest: Sha256
    kind: str | None = None
    role: str | None = None
    model_tier: str | None = None
    profile: Profile | None = None
    cli: str | None = None
    tools: tuple[str, ...] = ()
    commands: str | None = None
    network: str | None = None
    write: str | None = None
    rules: tuple[ManifestRule, ...] = ()
    skills: tuple[SkillReference, ...] = ()
    skipped: tuple[ManifestSkip, ...] = ()
    scripts: tuple[ScriptReference, ...] = ()
    missing_skills: tuple[str, ...] = ()
    blocked_items: tuple[str, ...] = ()  # đường dẫn hoặc mã gây chặn
    code_map_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # Rỗng thì không ghi, để manifest không có truy hồi giữ nguyên dạng cũ.
    knowledge: tuple[KnowledgeReference, ...] = Field(default=(), exclude_if=lambda value: not value)
    library: tuple[LibraryManifestReference, ...] = Field(default=(), exclude_if=lambda value: not value)
    library_omitted: tuple[LibraryManifestOmission, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )

    @classmethod
    def from_stage(cls, manifest: StageManifest) -> Self:
        """Chỉ giữ quyền và vị trí; bỏ mô tả skill và nội dung script."""
        return cls(
            stage_id=manifest.stage_id,
            digest=manifest.digest,
            kind=manifest.kind,
            role=manifest.role,
            model_tier=manifest.model_tier,
            profile=manifest.profile,
            cli=manifest.cli,
            tools=manifest.tools,
            commands=manifest.commands,
            network=manifest.network,
            write=manifest.write,
            rules=manifest.rules,
            skipped=manifest.skipped,
            scripts=tuple(
                ScriptReference(id=item.id, sha256=item.sha256, profile=item.profile)
                for item in manifest.scripts
            ),
            missing_skills=tuple(item.stack_item for item in manifest.missing_skills),
            skills=tuple(
                SkillReference(
                    id=item.id,
                    source=(
                        f"repository:{repo_skill_path(item.folder, item.id)}"
                        if item.source == "repository" and item.folder
                        else item.source
                    ),
                    sha256=item.sha256,
                    reason=item.reason,
                )
                for item in manifest.skills
            ),
        )


class ManifestPart(Contract):
    """Một phần của prompt: tên và cỡ, không có nội dung."""

    name: str
    kind: str
    required: bool
    tokens: Counter
    sha256: Sha256


class ManifestRecord(Contract):
    stage_id: str
    policy_epoch: Counter | None
    status: Literal["compiled", "blocked"]
    reason: str | None
    base_sha: GitSha
    config_digest: Sha256
    manifest_digest: Sha256
    pack_sha256: Sha256
    prompt_digest: Sha256 | None
    estimated_tokens: Counter
    window_tokens: int = Field(gt=0)
    manifest: ManifestMetadata
    parts: tuple[ManifestPart, ...]
    dropped: tuple[str, ...]

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if (self.status == "blocked") != (self.reason is not None) or (self.status == "compiled") != (
            self.prompt_digest is not None
        ):
            raise ValueError("manifest_status_invalid")
        if self.stage_id != self.manifest.stage_id or self.manifest_digest != self.manifest.digest:
            raise ValueError("manifest_metadata_mismatch")
        return self


def load_manifest(conn: Connection, project_id: str, attempt_id: str) -> ManifestRecord | None:
    row = (
        conn.execute(
            select(t.context_manifest).where(
                t.context_manifest.c.project_id == project_id,
                t.context_manifest.c.attempt_id == attempt_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return ManifestRecord.model_validate({name: row[name] for name in ManifestRecord.model_fields})


def save_manifest(conn: Connection, lease: Lease, record: ManifestRecord) -> None:
    run = fence(conn, lease)
    if run is None:
        raise LeaseLost("lease_lost")
    record = ManifestRecord.model_validate(record.model_dump())
    if record.stage_id != run.stage_id:
        raise ValueError("manifest_stage_mismatch")
    existing = load_manifest(conn, lease.project_id, lease.attempt_id)
    if existing is not None:
        if existing != record:
            raise ValueError("manifest_conflict")
        return
    conn.execute(
        insert(t.context_manifest).values(
            project_id=lease.project_id,
            attempt_id=lease.attempt_id,
            request_id=lease.request_id,
            stage_run_id=lease.run_id,
            **record.model_dump(mode="json"),
        )
    )


def record_outputs(
    conn: Connection,
    project_id: str,
    attempt_id: str,
    items: Iterable[tuple[str, int]],
) -> None:
    for digest, size in sorted(set(items)):
        conn.execute(
            insert(t.tool_output)
            .values(
                project_id=project_id,
                attempt_id=attempt_id,
                sha256=digest,
                size_bytes=size,
            )
            .on_conflict_do_nothing()
        )
