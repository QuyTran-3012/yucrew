"""Đọc Library theo quyền chủ sở hữu hoặc project."""

import hashlib
import json
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import BigInteger, func, select, text, tuple_
from sqlalchemy import cast as sql_cast
from sqlalchemy.engine import Connection

from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import decode_cursor, encode_cursor
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context.agent_bundle import Bundle, content_digest
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.contracts.library import (
    LibraryBinding,
    LibraryKind,
    LibraryPolicy,
    LibrarySource,
    LibraryStagePolicy,
)
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import pointer
from aegisflow.library import bindings, loader, registry
from aegisflow.library.lifecycle import _revoked
from aegisflow.library.scopes import ProposedScope

router = APIRouter()
Reader = Annotated[Actor, Depends(require_actor)]
Limit = Annotated[int, Query(ge=1, le=200)]


class LibraryUsageProject(Contract):
    projectId: str
    name: str
    paths: tuple[str, ...]


class LibraryUsageStack(Contract):
    stackId: str
    projects: tuple[LibraryUsageProject, ...]


class LibraryUsageResponse(Contract):
    items: tuple[LibraryUsageStack, ...]


@router.get("/api/v1/library/usage")
def library_usage(http: Request, actor: Reader) -> LibraryUsageResponse:
    with http.app.state.engine.connect() as conn:
        rows = conn.execute(
            select(t.project.c.id, t.project.c.name, t.project_library_binding.c.scopes)
            .join(t.project_member, t.project_member.c.project_id == t.project.c.id)
            .join(t.project_library_binding, t.project_library_binding.c.project_id == t.project.c.id)
            .where(t.project_member.c.actor_id == actor.id)
            .order_by(t.project.c.name, t.project.c.id)
        ).all()
    stacks: dict[str, list[LibraryUsageProject]] = {}
    for row in rows:
        paths: dict[str, set[str]] = {}
        for scope in row.scopes:
            paths.setdefault(scope["stack_id"], set()).add(scope["path"])
        for stack, folders in paths.items():
            stacks.setdefault(stack, []).append(
                LibraryUsageProject(projectId=row.id, name=row.name, paths=tuple(sorted(folders)))
            )
    return LibraryUsageResponse(
        items=tuple(
            LibraryUsageStack(stackId=stack, projects=tuple(stacks[stack])) for stack in sorted(stacks)
        )
    )


class StackView(Contract):
    id: str
    supports: dict[str, str]


class KindCount(Contract):
    kind: LibraryKind
    count: int


class LibraryReleaseView(Contract):
    digest: str
    version: str
    state: str
    revision: int
    counts: tuple[KindCount, ...]
    stacks: tuple[str, ...]
    revokedRights: int
    revokedOutdated: int
    active: bool
    createdAt: datetime
    approvedAt: datetime | None


class ReleaseList(Contract):
    items: tuple[LibraryReleaseView, ...]
    nextCursor: str | None


class LibrarySourceView(Contract):
    repository: str | None
    path: str | None
    anchor: str | None
    author: str | None
    license: str | None
    digest: str | None
    parentDigest: str | None
    revokedReason: Literal["rights", "outdated"] | None = None
    revokedRevision: int | None = None


def _source(source: LibrarySource) -> LibrarySourceView:
    return LibrarySourceView(
        repository=source.repository,
        path=source.path,
        anchor=source.anchor,
        author=source.author,
        license=source.license,
        digest=source.source_digest,
        parentDigest=source.parent_digest,
    )


class ItemView(Contract):
    stack: str | None
    id: str
    kind: LibraryKind
    digest: str
    state: Literal["usable", "unproven", "revoked_rights", "revoked_outdated"]
    sources: tuple[LibrarySourceView, ...] | None
    receiptDigest: str | None
    content: str | None


class ReleaseDetail(Contract):
    digest: str
    version: str
    state: str
    revision: int
    stacks: tuple[StackView, ...]
    items: tuple[ItemView, ...]


class LibraryPolicyView(Contract):
    policy: LibraryPolicy | None
    version: str | None
    pilotPassed: bool
    defaultStages: tuple[LibraryStagePolicy, ...]


class ProposalView(Contract):
    entries: tuple[ProposedScope, ...]
    omitted: int
    baseSha: str
    scannedAt: datetime


class BindingView(Contract):
    binding: LibraryBinding | None
    stacks: tuple[StackView, ...]
    proposal: ProposalView | None
    proposalDiffers: bool


def _owner(actor: Actor) -> None:
    if actor.kind != "owner":
        raise missing()


def _active(conn: Connection, http: Request) -> LibraryPolicy | None:
    version = pointer.active_version(conn)
    if version is None:
        bundle = http.app.state.agent_bundle
        return bundle.library_policy if bundle else None
    row = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    if row is None or content_digest(row.content) != row.content_digest:
        raise ApiError(503, "snapshot_corrupt", "Agent snapshot is unavailable")
    try:
        bundle = Bundle.model_validate(row.content)
        if bundle.version != version or bundle.subject.model_dump(mode="json") != row.subject:
            raise ValueError
        return bundle.library_policy
    except ValueError:
        raise ApiError(503, "snapshot_corrupt", "Agent snapshot is unavailable") from None


def _stacks(content: Any) -> tuple[StackView, ...]:
    return tuple(StackView(id=s.metadata.id, supports=dict(s.metadata.supports)) for s in content.stacks)


def _one(conn: Connection, digest: str) -> Any:
    if "\x00" in digest:
        raise missing()
    row = conn.execute(select(t.library_release).where(t.library_release.c.digest == digest)).first()
    if row is None:
        raise missing()
    return row


def _content(row: Any, digest: str) -> Any:
    if row is not None:
        try:
            return loader.load(row, digest)
        except loader.LibraryError:
            pass
    raise ApiError(503, "library_unavailable", "The library release cannot be read")


@router.get("/api/v1/library/releases")
def releases(http: Request, actor: Reader, cursor: str | None = None, limit: Limit = 50) -> ReleaseList:
    _owner(actor)
    number = sql_cast(func.substring(t.library_release.c.version, 2), BigInteger).label("number")
    with http.app.state.engine.connect() as conn:
        active = _active(conn, http)
        query = select(
            t.library_release.c.digest,
            t.library_release.c.version,
            t.library_release.c.state,
            t.library_release.c.revision,
            t.library_release.c.created_at,
            t.library_release.c.approved_at,
            number,
        ).where(t.library_release.c.version.op("~")(r"^r[1-9][0-9]*$"))
        if cursor is not None:
            try:
                value, row_id = decode_cursor(cursor)
                index = int(value)
                if str(index) != value or not 0 < index < 2**63:
                    raise ValueError
            except ValueError:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None
            query = query.where(tuple_(number, t.library_release.c.digest) < (index, row_id))
        rows = list(
            conn.execute(query.order_by(number.desc(), t.library_release.c.digest.desc()).limit(limit + 1))
        )
        more = len(rows) > limit
        rows = rows[:limit]
        following = encode_cursor(str(rows[-1].number), rows[-1].digest) if more else None
        digests = [row.digest for row in rows]
        summary = conn.execute(
            text("""
            SELECT i.release_digest, i.kind, count(*) AS total,
              count(*) FILTER (WHERE EXISTS (SELECT 1 FROM library_revocation v
                WHERE v.reason = 'rights' AND (i.source_digests @> jsonb_build_array(v.source_digest)
                  OR i.parent_digests @> jsonb_build_array(v.source_digest)))) AS rights,
              count(*) FILTER (WHERE EXISTS (SELECT 1 FROM library_revocation v
                WHERE v.reason = 'outdated' AND (i.source_digests @> jsonb_build_array(v.source_digest)
                  OR i.parent_digests @> jsonb_build_array(v.source_digest)))) AS outdated
            FROM library_item i WHERE i.release_digest = ANY(:digests)
            GROUP BY i.release_digest, i.kind ORDER BY i.release_digest, i.kind
        """),
            {"digests": digests},
        ).all()
        stacks = conn.execute(
            text("""
            SELECT r.digest, split_part(k.path, '/', 2) AS stack
            FROM library_release r CROSS JOIN LATERAL jsonb_object_keys(r.content->'files') AS k(path)
            WHERE r.digest = ANY(:digests) AND k.path ~ '^stacks/[^/]+/stack[.]yaml$'
            ORDER BY r.digest, stack
        """),
            {"digests": digests},
        ).all()
    return ReleaseList(
        items=tuple(
            LibraryReleaseView(
                digest=r.digest,
                version=r.version,
                state=r.state,
                revision=r.revision,
                counts=tuple(
                    KindCount(kind=s.kind, count=s.total) for s in summary if s.release_digest == r.digest
                ),
                stacks=tuple(s.stack for s in stacks if s.digest == r.digest),
                revokedRights=sum(s.rights for s in summary if s.release_digest == r.digest),
                revokedOutdated=sum(s.outdated for s in summary if s.release_digest == r.digest),
                active=bool(active and active.library_digest == r.digest),
                createdAt=r.created_at,
                approvedAt=r.approved_at,
            )
            for r in rows
        ),
        nextCursor=following,
    )


@router.get("/api/v1/library/policy")
def policy(http: Request, actor: Reader) -> LibraryPolicyView:
    _owner(actor)
    with http.app.state.engine.connect() as conn:
        current = _active(conn, http)
        version = (
            conn.scalar(
                select(t.library_release.c.version).where(
                    t.library_release.c.digest == current.library_digest
                )
            )
            if current
            else None
        )
    return LibraryPolicyView(
        policy=current,
        version=version,
        pilotPassed=registry.pilot_passed(),
        defaultStages=registry.default_stages(),
    )


@router.get("/api/v1/projects/{project_id}/library")
def project_library(project_id: str, http: Request, response: Response, actor: Reader) -> BindingView:
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        binding = bindings.current(conn, project_id)
        current = _active(conn, http)
        r, scan = t.repository_binding, t.project_library_scan
        found = conn.execute(
            select(scan)
            .join(
                r,
                (r.c.project_id == scan.c.project_id)
                & (r.c.id == scan.c.repository_id)
                & (r.c.epoch == scan.c.repository_epoch)
                & (r.c.remote_sha == scan.c.base_sha),
            )
            .where(
                scan.c.project_id == project_id,
                r.c.archived_at.is_(None),
                r.c.status == "ready",
                scan.c.proposal.is_not(None),
            )
        ).first()
        proposal = (
            ProposalView(
                entries=found.proposal["entries"],
                omitted=found.proposal["omitted"],
                baseSha=found.base_sha,
                scannedAt=found.scanned_at,
            )
            if found
            else None
        )
        differs = False
        if binding and proposal:
            proposed = {
                (entry.path, entry.stack_id, tuple(sorted(entry.versions.items())))
                for entry in proposal.entries
                if entry.stack_id is not None
            }
            confirmed = {
                (entry.path, entry.stack_id, tuple(sorted(entry.versions.items())))
                for entry in binding.scopes
            }
            differs = proposed != confirmed
        content = None
        if current:
            row = conn.execute(
                select(t.library_release).where(t.library_release.c.digest == current.library_digest)
            ).first()
            content = _content(row, current.library_digest)
    response.headers["ETag"] = etag_of(project_id, binding.revision if binding else 0)
    return BindingView(
        binding=binding,
        stacks=_stacks(content) if content else (),
        proposal=proposal,
        proposalDiffers=differs,
    )


def _detail(conn: Connection, digest: str) -> tuple[ReleaseDetail, str]:
    row = _one(conn, digest)
    content = _content(row, digest)
    revoked = _revoked(conn, digest)
    decisions = {row.source_digest: row for row in conn.execute(select(t.library_revocation))}
    records: list[ItemView] = []

    stack_id: str | None = None

    def add(
        item: Any,
        sources: tuple[LibrarySourceView, ...] = (),
        receipt: str | None = None,
        unproven: bool = False,
    ) -> None:
        rights = item.id in revoked["rights"]
        state = (
            "revoked_rights"
            if rights
            else "revoked_outdated"
            if item.id in revoked["outdated"]
            else "unproven"
            if unproven
            else "usable"
        )
        sources = tuple(
            source.model_copy(
                update={
                    "revokedReason": decisions[source.digest].reason,
                    "revokedRevision": decisions[source.digest].revision,
                }
            )
            if source.digest in decisions
            else source
            for source in sources
        )
        records.append(
            ItemView(
                stack=stack_id,
                id=item.id,
                kind=item.kind,
                digest=item.digest,
                state=state,
                sources=None if rights else sources,
                receiptDigest=receipt,
                content=None if rights else item.content,
            )
        )

    for rule in content.foundation_rules:
        add(rule.prose, tuple(_source(s) for s in rule.metadata.sources))
    for stack in content.stacks:
        stack_id = stack.metadata.id
        rules = {r.metadata.id: r for r in (*content.foundation_rules, *stack.rules)}
        for rule in stack.rules:
            add(rule.prose, tuple(_source(s) for s in rule.metadata.sources))
        stack_sources = tuple(
            LibrarySourceView(
                repository=None,
                path=path,
                anchor=None,
                author=None,
                license=None,
                digest=digest,
                parentDigest=None,
            )
            for path, digest in stack.metadata.source_digests.items()
        )
        for item in (stack.review, stack.syntax, stack.structure, *stack.test_templates.values()):
            if item:
                add(item, stack_sources)
        for item in stack.checks:
            data = json.loads(item.content)
            sources = tuple(
                _source(source) for rule_id in data["rule_ids"] for source in rules[rule_id].metadata.sources
            )
            add(item, sources or stack_sources, data.get("receipt"), data.get("receipt") is None)
        for item in stack.cases:
            data = json.loads(item.content)["case"]
            receipt = (data.get("verification") or {}).get("receipt_digest")
            add(
                item,
                tuple(_source(LibrarySource.model_validate(s)) for s in data["sources"]),
                receipt,
                receipt is None or data.get("state") == "draft",
            )
        for item in stack.file_templates.values():
            data = json.loads(item.content)
            receipt = (data.get("verification") or {}).get("receipt_digest")
            add(
                item,
                tuple(_source(LibrarySource.model_validate(s)) for s in data["sources"]),
                receipt,
                receipt is None or data.get("state") == "draft",
            )
    result = ReleaseDetail(
        digest=digest,
        version=row.version,
        state=row.state,
        revision=row.revision,
        stacks=_stacks(content),
        items=tuple(sorted(records, key=lambda x: x.id)),
    )
    tag = hashlib.sha256(
        canonical_json([digest, row.revision, {key: list(value) for key, value in revoked.items()}])
    ).hexdigest()
    return result, f'"{tag}"'


@router.get("/api/v1/library/releases/{digest}")
def detail(digest: str, http: Request, response: Response, actor: Reader) -> ReleaseDetail:
    _owner(actor)
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        result, tag = _detail(conn, digest)
    response.headers["ETag"] = tag
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/api/v1/library/releases/{digest}/export", responses={200: {"model": ReleaseDetail}})
def export(digest: str, http: Request, actor: Reader) -> Response:
    _owner(actor)
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        result, _ = _detail(conn, digest)
    result = result.model_copy(
        update={"items": tuple(item for item in result.items if item.state != "revoked_rights")}
    )
    return Response(
        canonical_json(result.model_dump(mode="json")),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="library.json"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
