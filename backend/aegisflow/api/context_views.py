"""Đọc output công cụ theo quyền project."""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, func, or_, select, tuple_
from starlette.responses import Response

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context.config import Condition, Profile
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.base import Contract
from aegisflow.contracts.library import LibraryKind, LibraryScope
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Budget, Cli

router = APIRouter()
_MAX_OUTPUT = 8 * 1024 * 1024


class SkillView(Contract):
    id: str
    summary: str
    available: bool
    reason: str | None
    conditions: Condition | None


class AgentView(Contract):
    id: str
    label: str
    kind: str
    role: str
    scope: str
    cli: Cli | None
    modelTier: str | None
    permissions: Profile
    budget: Budget | None
    skills: tuple[SkillView, ...]


class AgentsView(Contract):
    stages: tuple[AgentView, ...]
    unsupported: tuple[str, ...]


@router.get("/api/v1/agents")
def agents(http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> AgentsView:
    config = http.app.state.context_config
    if config is None:
        raise ApiError(503, "context_config_unavailable", "Context configuration is unavailable")
    registry = http.app.state.registry
    return AgentsView(
        stages=tuple(
            AgentView(
                id=key,
                label=stage.label,
                kind=stage.kind,
                role=stage.role,
                scope=stage.scope,
                cli=stage.cli,
                modelTier=stage.model_tier,
                permissions=config.profiles[key],
                budget=stage.budget,
                skills=tuple(
                    SkillView(
                        id=s.id,
                        summary=s.summary,
                        available=s.available,
                        reason=s.reason,
                        conditions=s.when.get(key),
                    )
                    for s in config.skills
                    if key in s.stages
                ),
            )
            for key, stage in registry.stages.items()
        ),
        unsupported=("graphify", "mcp", "conversation_compression"),
    )


@router.get("/api/v1/projects/{project_id}/stage-runs/{run_id}/attempts/{number}/outputs/{sha256}")
def tool_output(
    project_id: str,
    run_id: str,
    number: int,
    sha256: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
) -> Response:
    if any("\x00" in value for value in (project_id, run_id, sha256)):
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        row = conn.execute(
            select(t.tool_output.c.size_bytes)
            .select_from(
                t.tool_output.join(
                    t.attempt,
                    and_(
                        t.attempt.c.project_id == t.tool_output.c.project_id,
                        t.attempt.c.id == t.tool_output.c.attempt_id,
                    ),
                )
            )
            .where(
                t.attempt.c.project_id == project_id,
                t.attempt.c.stage_run_id == run_id,
                t.attempt.c.generation == number,
                t.tool_output.c.sha256 == sha256,
            )
        ).first()
        if row is None:
            raise missing()
    try:
        with BlobStore(http.app.state.settings.data_dir).open(sha256) as handle:
            data = handle.read(_MAX_OUTPUT + 1)
        if (
            len(data) != row.size_bytes
            or len(data) > _MAX_OUTPUT
            or hashlib.sha256(data).hexdigest() != sha256
        ):
            raise ArtifactError("artifact_corrupt")
    except (ArtifactError, OSError, ValueError):
        raise ApiError(409, "artifact_corrupt", "Artifact is corrupt") from None
    return Response(
        data,
        media_type="text/plain",
        headers={
            "Content-Disposition": 'attachment; filename="tool-output.txt"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        },
    )


class PartView(Contract):
    name: str
    kind: str
    required: bool
    tokens: int


class RuleView(Contract):
    path: str
    start: int
    end: int
    reason: str
    required: bool


class SelectedSkillView(Contract):
    id: str
    source: str
    reason: str


class SkipView(Contract):
    kind: str
    id: str
    reason: str


class OutputView(Contract):
    sha256: str
    size: int


class KnowledgeView(Contract):
    """Đoạn tri thức của lượt chạy; `skipped` là lý do đoạn không vào prompt."""

    sourceId: str
    version: int
    digest: str
    skipped: str | None
    shared: bool  # nguồn dùng chung, để màn hình dẫn đúng nơi


class LibraryItemView(Contract):
    releaseDigest: str
    version: str | None
    id: str
    kind: LibraryKind
    digest: str
    scopes: tuple[LibraryScope, ...]
    tokens: int
    outdated: bool
    revokedRights: bool


class LibraryOmissionView(Contract):
    id: str
    reason: str


class ContextAttemptView(Contract):
    number: int
    status: str | None
    reason: str | None
    codeMapReason: str | None = None
    blockedItems: tuple[str, ...]
    baseSha: str | None
    manifestDigest: str | None
    estimatedTokens: int | None
    windowTokens: int | None
    inputTokens: int | None
    outputTokens: int | None
    parts: tuple[PartView, ...]
    dropped: tuple[str, ...]
    rules: tuple[RuleView, ...]
    skills: tuple[SelectedSkillView, ...]
    skipped: tuple[SkipView, ...]
    missingSkills: tuple[str, ...]
    tools: tuple[str, ...]
    commands: str | None
    network: str | None
    write: str | None
    modelTier: str | None
    cli: str | None
    outputs: tuple[OutputView, ...]
    knowledge: tuple[KnowledgeView, ...]
    library: tuple[LibraryItemView, ...]
    libraryOmitted: tuple[LibraryOmissionView, ...]


class ContextTraceView(Contract):
    attempts: tuple[ContextAttemptView, ...]


def _tokens(records, key):
    values = [record.get(key) for record in records]
    return sum(values) if values and all(value is not None for value in values) else None


@router.get("/api/v1/projects/{project_id}/stage-runs/{run_id}/context")
def context_trace(
    project_id: str, run_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> ContextTraceView:
    if "\x00" in project_id or "\x00" in run_id:
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        if (
            conn.scalar(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.project_id == project_id, t.stage_run.c.id == run_id
                )
            )
            is None
        ):
            raise missing()
        attempts = conn.execute(
            select(t.attempt)
            .where(t.attempt.c.project_id == project_id, t.attempt.c.stage_run_id == run_id)
            .order_by(t.attempt.c.generation.desc())
            .limit(20)
        ).all()
        ids = [a.id for a in attempts]
        manifests = {
            r.attempt_id: r
            for r in conn.execute(
                select(t.context_manifest).where(
                    t.context_manifest.c.project_id == project_id, t.context_manifest.c.attempt_id.in_(ids)
                )
            )
        }
        usage = conn.execute(
            select(t.usage_record.c.attempt_id, t.usage_record.c.payload).where(
                t.usage_record.c.project_id == project_id, t.usage_record.c.attempt_id.in_(ids)
            )
        ).all()
        outputs = conn.execute(
            select(t.tool_output)
            .where(t.tool_output.c.project_id == project_id, t.tool_output.c.attempt_id.in_(ids))
            .order_by(t.tool_output.c.sha256)
        ).all()
        library_keys = {
            (x["release_digest"], x["item_id"])
            for r in manifests.values()
            for x in r.manifest.get("library", ())
        }
        revoked = (
            select(t.library_revocation.c.source_digest)
            .where(
                t.library_revocation.c.reason == "rights",
                or_(
                    t.library_item.c.source_digests.contains(
                        func.jsonb_build_array(t.library_revocation.c.source_digest)
                    ),
                    t.library_item.c.parent_digests.contains(
                        func.jsonb_build_array(t.library_revocation.c.source_digest)
                    ),
                ),
            )
            .exists()
        )
        library_rows = {
            (r.release_digest, r.item_id): (r.version, r.revoked)
            for r in conn.execute(
                select(
                    t.library_item.c.release_digest,
                    t.library_item.c.item_id,
                    t.library_release.c.version,
                    revoked.label("revoked"),
                )
                .join(t.library_release, t.library_release.c.digest == t.library_item.c.release_digest)
                .where(tuple_(t.library_item.c.release_digest, t.library_item.c.item_id).in_(library_keys))
            )
        }
        given = {x["source_id"] for r in manifests.values() for x in r.manifest.get("knowledge", ())}
        shared = set(
            conn.scalars(
                select(t.knowledge_source.c.id).where(
                    t.knowledge_source.c.id.in_(given), t.knowledge_source.c.project_id.is_(None)
                )
            )
        )
    entries = []
    for attempt in attempts:
        row = manifests.get(attempt.id)
        meta = row.manifest if row else {}
        records = [r.payload for r in usage if r.attempt_id == attempt.id]

        entries.append(
            ContextAttemptView(
                number=attempt.generation,
                status=row.status if row else None,
                reason=row.reason if row else None,
                codeMapReason=meta.get("code_map_reason"),
                blockedItems=tuple(meta.get("blocked_items", ())),
                baseSha=row.base_sha[:12] if row else None,
                manifestDigest=row.manifest_digest[:12] if row else None,
                estimatedTokens=row.estimated_tokens if row else None,
                windowTokens=row.window_tokens if row else None,
                inputTokens=_tokens(records, "input_total"),
                outputTokens=_tokens(records, "output_total"),
                parts=tuple(
                    PartView(**{k: x[k] for k in PartView.model_fields}) for x in (row.parts if row else ())
                ),
                dropped=tuple(row.dropped if row else ()),
                rules=tuple(
                    RuleView(**{k: x[k] for k in RuleView.model_fields}) for x in meta.get("rules", ())
                ),
                skills=tuple(
                    SelectedSkillView(**{k: x[k] for k in SelectedSkillView.model_fields})
                    for x in meta.get("skills", ())
                ),
                skipped=tuple(
                    SkipView(**{k: x[k] for k in SkipView.model_fields}) for x in meta.get("skipped", ())
                ),
                missingSkills=tuple(meta.get("missing_skills", ())),
                tools=tuple(meta.get("tools", ())),
                commands=meta.get("commands"),
                network=meta.get("network"),
                write=meta.get("write"),
                modelTier=meta.get("model_tier"),
                cli=meta.get("cli"),
                outputs=tuple(
                    OutputView(sha256=o.sha256, size=o.size_bytes)
                    for o in outputs
                    if o.attempt_id == attempt.id
                ),
                library=tuple(
                    LibraryItemView(
                        releaseDigest=x["release_digest"],
                        version=library_rows.get((x["release_digest"], x["item_id"]), (None, False))[0],
                        id=x["item_id"],
                        kind=x["kind"],
                        digest=x["item_digest"],
                        scopes=x["scopes"],
                        tokens=x["tokens"],
                        outdated=x.get("outdated", False),
                        revokedRights=library_rows.get((x["release_digest"], x["item_id"]), (None, False))[1],
                    )
                    for x in meta.get("library", ())
                ),
                libraryOmitted=tuple(
                    LibraryOmissionView(id=x["id"], reason=x["reason"])
                    for x in meta.get("library_omitted", ())
                ),
                knowledge=tuple(
                    KnowledgeView(
                        sourceId=x["source_id"],
                        version=x["version"],
                        digest=x["digest"],
                        skipped=x.get("skipped"),
                        shared=x["source_id"] in shared,
                    )
                    for x in meta.get("knowledge", ())
                ),
            )
        )
    return ContextTraceView(attempts=tuple(entries))
