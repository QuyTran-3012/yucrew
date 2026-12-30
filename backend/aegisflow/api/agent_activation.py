"""Duyệt, dùng bản cài và quay lại snapshot qua Registry."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import Connection, insert, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on

from aegisflow.api.agent_drafts import _installed, _missing, _owner, _visible
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    CommandContext,
    Conflict,
    Recorded,
    Stale,
    _fingerprint,
    check_version,
    run_command,
)
from aegisflow.api.evaluation_release import release_matrix
from aegisflow.api.evaluation_versions import OBJECT_ID
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.context.agent_activation import (
    ActivateBody,
    HistoryItem,
    HistoryPage,
    InstalledBody,
    RollbackBody,
    history_page,
    prepare,
    sharing,
)
from aegisflow.context.agent_bundle import Bundle
from aegisflow.context.agent_proposals import mark_stale
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import pointer
from aegisflow.evaluation.release_state import read_state, registry_evidence
from aegisflow.library import lifecycle

router = APIRouter()


def _change(
    action: str,
    body: ActivateBody | InstalledBody | RollbackBody,
    http: Request,
    actor: Actor,
    draft_id: str | None = None,
    *,
    context: CommandContext | None = None,
) -> Response:
    _owner(actor)
    ctx = context or _context(None, http, actor)
    installed = _installed(http)
    version = (
        body.digest
        if isinstance(body, ActivateBody)
        else body.version
        if isinstance(body, RollbackBody)
        else installed.version
    )
    with ctx.engine.connect() as conn:
        snapshot = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
    failure = prepare(snapshot, installed)
    try:
        policy = Bundle.model_validate(snapshot.content).library_policy if snapshot else None
    except ValueError:
        policy = None
    matrix = release_matrix(http)
    fingerprint = _fingerprint(f"{action}:{draft_id}", body, ctx.if_match)

    def replay(conn: Connection):
        detail = conn.scalar(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "agent_registry.command",
                t.audit_log.c.detail["key"].astext == ctx.idempotency_key,
            )
        )
        if detail is None:
            exists = conn.scalar(
                select(t.evaluation_version.c.revision).where(
                    t.evaluation_version.c.actor_id == actor.id,
                    t.evaluation_version.c.command_key == ctx.idempotency_key,
                )
            )
            return Conflict("idempotency_conflict") if exists is not None else None
        if detail.get("draftId") is not None and not conn.scalar(
            select(t.agent_draft.c.id).where(t.agent_draft.c.id == detail["draftId"], _visible(actor))
        ):
            raise _missing()
        return (
            Recorded({"revision": detail["revision"]})
            if detail["fingerprint"] == fingerprint
            else Conflict("idempotency_conflict")
        )

    def handle(conn: Connection):
        if policy is not None:
            lifecycle._lock(conn)
            approved = conn.scalar(
                select(t.library_release.c.digest).where(
                    t.library_release.c.digest == policy.library_digest,
                    t.library_release.c.state == "approved",
                )
            )
            if approved is None:
                return Conflict("library_missing")
            revoked = lifecycle._revoked(conn, policy.library_digest)
            if revoked["rights"] or (action != "rollback" and revoked["outdated"]):
                return Conflict("library_revoked")
        current = pointer.lock_latest(conn)
        revision = current.revision if current else 0
        draft = None
        if isinstance(body, ActivateBody):
            draft = conn.execute(
                select(t.agent_draft).where(t.agent_draft.c.id == draft_id, _visible(actor)).with_for_update()
            ).first()
            if draft is None:
                raise _missing()
            problem = check_version(
                f"agent-draft:{draft.id}", draft.revision, if_match=ctx.if_match, seen_revision=body.revision
            )
            if problem is not None:
                return problem
            if draft.state != "checked" or draft.checked_digest != version:
                return Stale(draft.revision)
            if draft.base_version != (current.subject_version if current else installed.version):
                return Conflict("base_changed")
            from aegisflow.context.agent_changes import Changes

            try:
                changes = Changes.model_validate(draft.changes.get("data", draft.changes))
            except ValidationError:
                return Conflict("check_failed")
            projects = {
                project
                for skill in changes.added_skills.values()
                for project in (*(skill.projects or ()), *(skill.repository or {}))
            }
            if projects:
                members = set(
                    conn.scalars(
                        select(t.project_member.c.project_id)
                        .where(
                            t.project_member.c.actor_id == actor.id,
                            t.project_member.c.project_id.in_(projects),
                        )
                        .order_by(t.project_member.c.project_id)
                        .with_for_update(read=True)
                    )
                )
                if members != projects:
                    return Conflict("scope_changed")
            result = draft.check_result or {}
            if (
                result.get("passed") is not True
                or not result.get("checks")
                or not all(check.get("passed") is True for check in result["checks"])
            ):
                return Conflict("check_failed")
            problem = sharing(conn, draft.id, actor.id, version, body.share)
            if problem is not None:
                return problem
        else:
            problem = check_version(
                OBJECT_ID, revision, if_match=ctx.if_match, seen_revision=body.pointerRevision
            )
            if problem is not None:
                return problem
        if body.pointerRevision != revision:
            return Stale(revision)
        earlier = pointer.last_active(conn, version) if action == "rollback" else None
        if action == "rollback" and earlier is None:
            return Conflict("version_never_active")
        if isinstance(body, InstalledBody) and current and not body.discardEdits:
            origin = conn.scalar(
                select(t.agent_snapshot.c.origin).where(t.agent_snapshot.c.version == current.subject_version)
            )
            if origin != "installed":
                return Conflict("edited_version_active")
        if failure is not None:
            return Conflict(failure)
        assert snapshot is not None
        saved = conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)).first()
        if saved is None:
            return Conflict("snapshot_missing")
        if (
            saved.content_digest != snapshot.content_digest
            or saved.content != snapshot.content
            or saved.subject != snapshot.subject
        ):
            return Conflict("snapshot_corrupt")
        release = read_state(
            conn, matrix, http.app.state.release_host.profile, http.app.state.release_host.commit
        )
        if release.missing:
            return Conflict("release_receipt_missing")
        runs, evidence = registry_evidence(conn, version)
        unevaluated = evidence == "evaluation_missing"
        if action != "rollback":
            assert isinstance(body, ActivateBody | InstalledBody)
            if evidence == "evaluation_failed":
                return Conflict(evidence)
            if runs and body.confirmUnevaluated:
                return Conflict("evaluation_exists")
            if unevaluated and not body.confirmUnevaluated:
                return Conflict("evaluation_missing")
        elif evidence == "evaluation_failed":
            return Conflict("evaluation_failed")
        share = (
            earlier.share_confirmation
            if earlier
            else body.share.model_dump(mode="json")
            if isinstance(body, ActivateBody) and body.share
            else None
        )
        created = pointer.append(
            conn,
            after=revision,
            action="rollback" if action == "rollback" else "activate",
            subject_version=version,
            snapshot_version=version,
            subject=snapshot.subject,
            unevaluated=earlier.unevaluated if earlier else unevaluated,
            share_confirmation=share,
            profile=release.decision.profile,
            receipt_ids=list(release.receipt_ids),
            run_ids=list(runs),
            reason=body.reason,
            actor_id=actor.id,
            command_key=ctx.idempotency_key,
        )
        if created is None:
            newest = pointer.latest(conn)
            return Stale(newest.revision if newest else 0)
        mark_stale(conn, version)
        if draft is not None:
            conn.execute(
                update(t.agent_draft)
                .where(t.agent_draft.c.id == draft.id)
                .values(state="activated", revision=draft.revision + 1)
            )
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="agent_registry.command",
                detail={
                    "revision": created,
                    "version": version,
                    "draftId": draft_id,
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                },
            )
        )
        return Recorded({"revision": created})

    return run_command(ctx, "evaluation-version", OBJECT_ID, body, handle, replay=replay)


@router.post("/api/v1/agent-drafts/{draft_id}/activate")
def activate(
    draft_id: str, body: ActivateBody, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _change("activate", body, http, actor, draft_id)


@router.post("/api/v1/agent-registry/use-installed")
def use_installed(body: InstalledBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _change("use-installed", body, http, actor)


@router.post("/api/v1/agent-registry/rollback")
def rollback(body: RollbackBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _change("rollback", body, http, actor)


@router.get("/api/v1/agent-registry/history", response_model=HistoryPage)
def history(
    http: Request,
    response: Response,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> HistoryPage:
    _owner(actor)
    installed = _installed(http)
    table = t.evaluation_version
    query = (
        select(table, t.actor.c.name.label("actor_name"))
        .join(t.actor, t.actor.c.id == table.c.actor_id)
        .where(table.c.scope == pointer.SCOPE)
    )
    with http.app.state.engine.connect() as conn:
        rows, following = history_page(conn, query, cursor, limit)
        versions = {r.subject_version for r in rows}
        snapshots = {
            r.version: r
            for r in conn.execute(select(t.agent_snapshot).where(t.agent_snapshot.c.version.in_(versions)))
        }
        run = t.evaluation_run.c
        keys = (run.subject_version, run.case_id, run.case_version, run.evidence_kind)
        latest = conn.execute(
            select(t.evaluation_run)
            .where(run.subject_version.in_(versions))
            .ext(distinct_on(*keys))
            .order_by(*keys, run.recorded_at.desc(), run.seq.desc())
        ).all()
        failed = {r.subject_version for r in latest if r.verdict != "passed"}
        current = pointer.latest(conn)
        policies = {}
        for version, snapshot in snapshots.items():
            try:
                policy = Bundle.model_validate(snapshot.content).library_policy
                if policy is not None:
                    policies[version] = policy.library_digest
            except ValueError:
                pass
        allowed = set()
        library_versions = {}
        rights = set()
        if policies:
            release, item, revoked = t.library_release, t.library_item, t.library_revocation
            rows_library = conn.execute(
                select(release.c.digest, release.c.version, release.c.state, revoked.c.reason)
                .outerjoin(item, item.c.release_digest == release.c.digest)
                .outerjoin(
                    revoked,
                    or_(
                        item.c.source_digests.op("?")(revoked.c.source_digest),
                        item.c.parent_digests.op("?")(revoked.c.source_digest),
                    ),
                )
                .where(release.c.digest.in_(set(policies.values())))
            ).all()
            library_versions = {row.digest: row.version for row in rows_library}
            rights = {row.digest for row in rows_library if row.reason == "rights"}
            allowed = {row.digest for row in rows_library if row.state == "approved"} - rights
    usable = {
        version: prepare(snapshot, installed) is None
        and version not in failed
        and (version not in policies or policies[version] in allowed)
        for version, snapshot in snapshots.items()
    }
    response.headers["ETag"] = etag_of(OBJECT_ID, current.revision if current else 0)
    return HistoryPage(
        items=tuple(
            HistoryItem(
                revision=row.revision,
                version=row.subject_version,
                action=row.action,
                actorName=row.actor_name,
                reason=row.reason,
                time=row.created_at,
                unevaluated=row.unevaluated,
                shared=row.share_confirmation is not None,
                rollbackAvailable=usable.get(row.subject_version, False),
                libraryVersion=library_versions.get(policies.get(row.subject_version)),
                libraryRevoked=policies.get(row.subject_version) in rights,
            )
            for row in rows
        ),
        nextCursor=following,
    )
