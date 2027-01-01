"""Nhận token GitHub qua hộp chỉ worker mở được."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import SecretStr
from sqlalchemy import insert, select

from aegisflow.admin.owner import OwnerError
from aegisflow.admin.profiles import valid_profile_ref
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    PreconditionRequired,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.repository_rules import normalize_url
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, Flag, Revision
from aegisflow.db.engine import etag_of
from aegisflow.db.tables import audit_log, github_token_draft, repository_binding, repository_profile
from aegisflow.delivery import github_token
from aegisflow.delivery.token_lock import profile_lock
from aegisflow.effective_settings import for_request


class GitHubTokenFields(Contract):
    profileRef: str
    canRead: Flag
    canPush: Flag
    canOpenPr: Flag
    repositoryUrl: str | None = None
    revision: Revision | None = None


class GitHubTokenBody(GitHubTokenFields):
    token: SecretStr


class GitHubTokenDraft(Contract):
    id: str
    revision: Revision
    state: Literal["pending"]


class GitHubTokenRecorded(Contract):
    kind: Literal["recorded"]
    value: GitHubTokenDraft


class GitHubTokenCancelValue(Contract):
    revision: Revision


class GitHubTokenCancelRecorded(Contract):
    kind: Literal["recorded"]
    value: GitHubTokenCancelValue


router = APIRouter()


@router.post(
    "/api/v1/projects/{project_id}/github-token-drafts", status_code=201, response_model=GitHubTokenRecorded
)
def create_draft(body: GitHubTokenBody, ctx: Annotated[CommandContext, Depends(command_context)]):
    token = body.token.get_secret_value()
    public = GitHubTokenFields(**body.model_dump(exclude={"token"}))
    if not valid_profile_ref(public.profileRef):
        raise ApiError(422, "invalid_input", "Invalid input")
    for value in (public.profileRef, public.repositoryUrl, ctx.project_id):
        if value is not None:
            try:
                raw = value.encode()
            except UnicodeError:
                raise ApiError(422, "invalid_input", "Invalid input") from None
            if token in value or mask_secrets(raw) != raw:
                raise ApiError(422, "invalid_input", "Invalid input")

    def handle(conn):
        if not token or token in public.profileRef or token in ctx.project_id:
            return Blocked(("invalid_input",))
        existing = (
            conn.execute(
                select(repository_profile)
                .where(
                    repository_profile.c.project_id == ctx.project_id,
                    repository_profile.c.ref == public.profileRef,
                )
                .with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        if existing is not None:
            if public.revision is None:
                return PreconditionRequired()
            stale = check_version(
                public.profileRef, existing["revision"], if_match=ctx.if_match, seen_revision=public.revision
            )
            if stale is not None:
                return stale
        url = (
            normalize_url(public.repositoryUrl)
            if public.repositoryUrl is not None
            else conn.scalar(
                select(repository_binding.c.url).where(
                    repository_binding.c.project_id == ctx.project_id,
                    repository_binding.c.archived_at.is_(None),
                )
            )
        )
        if public.repositoryUrl is not None and url is None:
            return Blocked(("invalid_input",))
        identity = uuid4().hex
        try:
            github_token.create(
                conn,
                ctx.project_id,
                public.profileRef,
                identity,
                token,
                public.canRead,
                public.canPush,
                public.canOpenPr,
                repository_url=url,
            )
        except github_token.DraftError as error:
            return Blocked((str(error),))
        except UnicodeError:
            return Blocked(("invalid_input",))
        conn.execute(
            insert(audit_log).values(
                actor_id=ctx.actor.id,
                project_id=ctx.project_id,
                action="github.token.check",
                detail={"profile": public.profileRef},
            )
        )
        return Recorded({"id": identity, "revision": 1, "state": "pending"}, 201)

    return run_command(ctx, "github-token-draft", "github-token-drafts", public, handle)


class GitHubTokenRevisionBody(Contract):
    revision: Revision


@router.post(
    "/api/v1/projects/{project_id}/github-token-drafts/{identity}/cancel",
    response_model=GitHubTokenCancelRecorded,
)
def cancel_draft(
    identity: str, body: GitHubTokenRevisionBody, ctx: Annotated[CommandContext, Depends(command_context)]
):
    def handle(conn):
        row = (
            conn.execute(
                select(github_token_draft)
                .where(github_token_draft.c.id == identity, github_token_draft.c.project_id == ctx.project_id)
                .with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ApiError(404, "not_found", "Not found")
        stale = check_version(identity, row["revision"], if_match=ctx.if_match, seen_revision=body.revision)
        if stale is not None:
            return stale
        try:
            github_token.cancel(conn, identity, body.revision)
        except github_token.DraftError:
            return Conflict("draft_closed")
        conn.execute(
            insert(audit_log).values(
                actor_id=ctx.actor.id,
                project_id=ctx.project_id,
                action="github.token.cancel",
                detail={"profile": row["profile_ref"]},
            )
        )
        return Recorded({"revision": body.revision + 1})

    return run_command(ctx, "github-token-cancel", identity, body, handle)


class GitHubTokenStatus(Contract):
    profileRef: str
    stored: Flag
    storedAt: str | None
    checkedAt: str | None
    result: str | None
    revision: Revision
    etag: str
    simulated: Flag
    draftId: str | None
    state: str | None


@router.get("/api/v1/projects/{project_id}/github-token-status", response_model=GitHubTokenStatus)
def token_status(
    project_id: str, profileRef: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
):
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        if not valid_profile_ref(profileRef):
            raise ApiError(422, "invalid_input", "Invalid input")
        profile = (
            conn.execute(
                select(repository_profile).where(
                    repository_profile.c.project_id == project_id, repository_profile.c.ref == profileRef
                )
            )
            .mappings()
            .one_or_none()
        )
        draft = (
            conn.execute(
                select(
                    github_token_draft.c.id,
                    github_token_draft.c.state,
                    github_token_draft.c.result_code,
                    github_token_draft.c.completed_at,
                )
                .where(
                    github_token_draft.c.project_id == project_id,
                    github_token_draft.c.profile_ref == profileRef,
                )
                .order_by(github_token_draft.c.created_at.desc(), github_token_draft.c.id.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        revision = profile["revision"] if profile else 1
        checked = draft is not None and draft["state"] in ("saved", "failed")
        return GitHubTokenStatus(
            profileRef=profileRef,
            stored=profile["token_stored"] if profile else False,
            storedAt=profile["token_stored_at"].isoformat()
            if profile and profile["token_stored_at"]
            else None,
            checkedAt=(
                draft["completed_at"].isoformat()
                if checked and draft is not None
                else profile["token_checked_at"].isoformat()
                if profile and profile["token_checked_at"]
                else None
            ),
            result=draft["result_code"] if draft else profile["token_result"] if profile else None,
            revision=revision,
            etag=etag_of(profileRef, revision),
            simulated=for_request(http).github == "simulated",
            draftId=draft["id"] if draft else None,
            state=draft["state"] if draft else None,
        )


class GitHubTokenRemoveBody(Contract):
    profileRef: str
    revision: Revision


@router.post(
    "/api/v1/projects/{project_id}/github-token-remove", status_code=201, response_model=GitHubTokenRecorded
)
def remove_token(body: GitHubTokenRemoveBody, ctx: Annotated[CommandContext, Depends(command_context)]):
    if not valid_profile_ref(body.profileRef):
        raise ApiError(422, "invalid_input", "Invalid input")

    def handle(conn):
        profile = (
            conn.execute(
                select(repository_profile).where(
                    repository_profile.c.project_id == ctx.project_id,
                    repository_profile.c.ref == body.profileRef,
                )
            )
            .mappings()
            .one_or_none()
        )
        if profile is None:
            raise ApiError(404, "not_found", "Not found")
        stale = check_version(
            body.profileRef, profile["revision"], if_match=ctx.if_match, seen_revision=body.revision
        )
        if stale is not None:
            return stale
        try:
            with profile_lock(ctx.engine, ctx.project_id, body.profileRef):
                identity = uuid4().hex
                github_token.create(
                    conn,
                    ctx.project_id,
                    body.profileRef,
                    identity,
                    "remove",
                    False,
                    False,
                    False,
                    purpose="remove",
                )
        except OwnerError:
            return Blocked(("profile_busy",))
        except github_token.DraftError as error:
            return Blocked((str(error),))
        conn.execute(
            insert(audit_log).values(
                actor_id=ctx.actor.id,
                project_id=ctx.project_id,
                action="github.token.remove.request",
                detail={"profile": body.profileRef},
            )
        )
        return Recorded({"id": identity, "revision": 1, "state": "pending"}, 201)

    return run_command(ctx, "github-token-remove", "github-token-remove", body, handle)
