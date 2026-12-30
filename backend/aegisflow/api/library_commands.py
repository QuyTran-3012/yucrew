"""Lệnh nhập, duyệt, thu hồi thư viện và xác nhận stack của project."""

from collections import Counter
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import Connection, insert, select

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, Stale, _fingerprint, check_version, run_command
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.library import KindCount, _active, _content, _detail, _owner
from aegisflow.api.project_lock import lock_project
from aegisflow.api.security import require_actor, require_project, writer
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.contracts.library import LibraryBinding, LibraryKind, LibraryScope
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.library import bindings, lifecycle, withdrawal
from aegisflow.library.loader import LibraryError
from aegisflow.library.scopes import matches_versions

router = APIRouter()


class InstalledLibrary(Contract):
    digest: str
    counts: tuple[KindCount, ...]
    unproven: tuple[str, ...]
    imported: bool


@router.get("/api/v1/library/installed", response_model=InstalledLibrary)
def installed(http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> InstalledLibrary:
    _owner(actor)
    try:
        candidate = lifecycle.prepare(http.app.state.evals_root / "library")
    except LibraryError as error:
        raise ApiError(503, error.code, "Library is unavailable") from None
    with http.app.state.engine.connect() as conn:
        imported = (
            conn.scalar(
                select(t.library_release.c.digest).where(t.library_release.c.digest == candidate.digest)
            )
            is not None
        )
    counts: Counter[LibraryKind] = Counter(ref.kind for ref in candidate.references)
    return InstalledLibrary(
        digest=candidate.digest,
        counts=tuple(KindCount(kind=kind, count=count) for kind, count in sorted(counts.items())),
        unproven=candidate.unproven,
        imported=imported,
    )


class ImportBody(Contract):
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RevisionBody(Contract):
    revision: Annotated[int, Field(strict=True, ge=0)]


class RevokeBody(Contract):
    sourceDigest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    reason: Literal["rights", "outdated"]
    revision: Annotated[int, Field(strict=True, ge=1)] | None


class BindingBody(RevisionBody):
    scopes: Annotated[tuple[LibraryScope, ...], Field(max_length=500)]


class ReleaseRecorded(Contract):
    kind: Literal["recorded"]
    value: lifecycle.Release


class RevocationRecorded(Contract):
    kind: Literal["recorded"]
    value: withdrawal.Revocation


class BindingRecorded(Contract):
    kind: Literal["recorded"]
    value: LibraryBinding


def _answer(model: type[Contract]) -> dict[int | str, dict[str, Any]]:
    """`run_command` trả thẳng `Response`, nên kiểu phải khai riêng để client web sinh được."""
    return {200: {"model": model}}


def _stored(conn: Connection, actor: Actor, key: str) -> Any:
    return conn.scalar(
        select(t.audit_log.c.detail).where(
            t.audit_log.c.actor_id == actor.id,
            t.audit_log.c.action == "library.command",
            t.audit_log.c.detail["key"].astext == key,
        )
    )


def _global(action: str, resource: str, body: Contract, http: Request, actor: Actor) -> Response:
    _owner(actor)
    ctx = _context(None, http, actor)
    fingerprint = _fingerprint(action + ":" + resource, body, ctx.if_match)
    with ctx.engine.connect() as conn:
        exists = _stored(conn, actor, ctx.idempotency_key) is not None
    candidate = None
    prepared = None
    if not exists and action == "import":
        try:
            candidate = lifecycle.prepare(http.app.state.evals_root / "library")
        except LibraryError as error:
            raise ApiError(503, error.code, "Library is unavailable") from None
    if not exists and action == "revoke":
        try:
            prepared = withdrawal.prepare(ctx.engine)
        except LibraryError as error:
            raise ApiError(503, error.code, "Library is unavailable") from None

    def replay(conn: Connection):
        data = _stored(conn, actor, ctx.idempotency_key)
        if data is None:
            return None
        return (
            Recorded(data["value"])
            if data["fingerprint"] == fingerprint
            else Conflict("idempotency_conflict")
        )

    def handle(conn: Connection):
        lifecycle._lock(conn)
        if action == "import":
            assert isinstance(body, ImportBody) and candidate is not None
            if body.digest != candidate.digest:
                return Conflict("library_changed")
            value = lifecycle.import_release(conn, candidate, actor.id).model_dump(mode="json")
        elif action == "approve":
            assert isinstance(body, RevisionBody)
            row = conn.execute(
                select(t.library_release).where(t.library_release.c.digest == resource)
            ).first()
            if row is None:
                raise missing()
            view, tag = _detail(conn, resource)
            supplied = (
                (etag_of("library:" + resource, row.revision) if ctx.if_match == tag else "invalid")
                if ctx.if_match
                else None
            )
            failure = check_version(
                "library:" + resource, row.revision, if_match=supplied, seen_revision=body.revision
            )
            if failure:
                return failure
            try:
                value = lifecycle.approve(conn, resource, body.revision, actor.id).model_dump(mode="json")
            except lifecycle.LifecycleError as error:
                if error.code == "missing":
                    raise missing() from None
                if error.code in ("not_verified", "library_revoked"):
                    ids = error.ids or tuple(i.id for i in view.items if i.state == "unproven")
                    raise ApiError(409, error.code, "Library cannot be approved", ids=ids) from None
                return Conflict(error.code)
        else:
            assert isinstance(body, RevokeBody) and prepared is not None
            previous = conn.execute(
                select(t.library_revocation).where(t.library_revocation.c.source_digest == body.sourceDigest)
            ).first()
            revision = previous.revision if previous else None
            if revision != body.revision:
                raise ApiError(409, "stale", "The decision has changed", revision=revision)
            try:
                value = withdrawal.revoke(
                    conn,
                    prepared,
                    body.sourceDigest,
                    reason=body.reason,
                    actor_id=actor.id,
                    expected_revision=body.revision,
                ).model_dump(mode="json")
            except withdrawal.WithdrawalError as error:
                if error.code == "missing":
                    raise ApiError(404, "missing", "Not found") from None
                return Conflict(error.code)
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="library.command",
                detail={"key": ctx.idempotency_key, "fingerprint": fingerprint, "value": value},
            )
        )
        return Recorded(value)

    result = run_command(ctx, "library-command", resource, body, handle, replay=replay)
    if action == "revoke" and result.status_code == 409 and b'"stale"' in result.body:
        prepared = withdrawal.prepare(ctx.engine)
        result = run_command(ctx, "library-command", resource, body, handle, replay=replay)
    return result


@router.post("/api/v1/library/import", responses=_answer(ReleaseRecorded))
def import_library(body: ImportBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _global("import", "installed", body, http, actor)


@router.post("/api/v1/library/releases/{digest}/approve", responses=_answer(ReleaseRecorded))
def approve_library(
    digest: str, body: RevisionBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _global("approve", digest, body, http, actor)


@router.post("/api/v1/library/revoke", responses=_answer(RevocationRecorded))
def revoke_library(body: RevokeBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _global("revoke", body.sourceDigest, body, http, actor)


@router.post("/api/v1/projects/{project_id}/library", responses=_answer(BindingRecorded))
def confirm_library(
    project_id: str, body: BindingBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    ctx = _context(project_id, http, actor)
    with ctx.engine.connect() as conn:
        require_project(actor, project_id, conn)
        _owner(actor)
        policy = _active(conn, http)
        row = (
            conn.execute(
                select(t.library_release).where(t.library_release.c.digest == policy.library_digest)
            ).first()
            if policy
            else None
        )
        content = _content(row, policy.library_digest) if policy else None

    stacks = tuple(item.metadata for item in content.stacks) if content else ()

    def handle(conn: Connection):
        lifecycle._lock(conn)
        active = _active(conn, http)
        if (
            content is None
            or policy is None
            or active is None
            or active.library_digest != policy.library_digest
        ):
            return Conflict("library_missing")
        lock_project(conn, project_id)
        by_id = {stack.id: stack for stack in stacks}
        for scope in body.scopes:
            stack = by_id.get(scope.stack_id)
            if stack is None:
                raise ApiError(422, "unknown_stack", "Library binding is invalid", folder=scope.path)
            conditions = {name: value for name, value in stack.supports.items() if name in scope.versions}
            if not matches_versions(scope.versions, conditions):
                raise ApiError(422, "unsupported_version", "Library binding is invalid", folder=scope.path)
        current = bindings.current(conn, project_id)
        revision = current.revision if current else 0
        failure = check_version(project_id, revision, if_match=ctx.if_match, seen_revision=body.revision)
        if failure:
            return failure
        try:
            binding = bindings.confirm(
                conn,
                project_id,
                body.scopes,
                stacks=stacks,
                expected_revision=body.revision,
                actor_id=actor.id,
            )
        except bindings.BindingError as error:
            if error.code == "stale":
                return Stale(revision)
            raise ApiError(422, error.code, "Library binding is invalid") from None
        return Recorded(binding.model_dump(mode="json"))

    return run_command(ctx, "library-binding", project_id, body, handle)
