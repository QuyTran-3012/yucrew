"""Xác nhận đúng đích trước mọi hiệu ứng bootstrap."""

import hashlib
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import Connection, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.bootstrap import PreviewBody, compute, owner, select_template
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Blocked, Conflict, Recorded, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.bootstrap.binding import OPERATIONS, OperationKind, Target, consent_digest, seed
from aegisflow.contracts.base import Contract, Sha256
from aegisflow.db import tables as t

router = APIRouter(prefix="/api/v1/bootstrap")


class TargetBody(PreviewBody):
    target: Target


class IntentBody(TargetBody):
    consentDigest: Sha256
    allowedOperations: tuple[OperationKind, ...]


class SeedView(Contract):
    path: str
    text: str


class BootstrapOperationView(Contract):
    code: OperationKind
    status: Literal["intended", "confirmed", "failed", "unknown"] | None = None


class TargetView(Contract):
    target: Target
    seed: SeedView
    operations: tuple[BootstrapOperationView, ...]
    consentDigest: Sha256
    creation: Literal["off", "available"]


class IntentView(Contract):
    id: str
    status: Literal["agreed", "active", "done", "stopped"]
    target: Target
    operations: tuple[BootstrapOperationView, ...]
    stopCode: str | None
    repositoryUrl: str | None = None
    seedCommit: str | None = None
    projectId: str | None = None
    requestId: str | None = None
    repository: Literal["none", "checking", "ready", "failed"] = "none"
    baseMatchesSeed: bool | None = None


def _choice(body: TargetBody) -> PreviewBody:
    return PreviewBody(
        template=body.template, version=body.version, profile=body.profile, options=body.options
    )


def _prepare(body: TargetBody, request: Request):
    choice = _choice(body)
    current = compute(request, choice)
    path, content = seed(body.target, select_template(request, choice))
    digest = hashlib.sha256(content.encode()).hexdigest()
    return current, path, content, digest


@router.post("/targets", response_model=TargetView)
def targets(body: TargetBody, request: Request, actor: Annotated[Actor, Depends(writer)]) -> TargetView:
    owner(actor)
    current, path, content, digest = _prepare(body, request)
    return TargetView(
        target=body.target,
        seed=SeedView(path=path, text=content),
        operations=tuple(BootstrapOperationView(code=op) for op in OPERATIONS),
        consentDigest=consent_digest(current.digest, body.target, digest, OPERATIONS),
        creation=current.creation,
    )


def _recorded(identifier: str) -> Recorded:
    return Recorded({"intentId": identifier, "status": "agreed"})


@router.post("/intents")
def intents(body: IntentBody, request: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    owner(actor)
    prepared = None
    preparation_error = None
    try:
        prepared = _prepare(body, request)
    except ApiError as error:
        preparation_error = error
    ctx = _context(None, request, actor)

    def replay(conn: Connection):
        saved = conn.execute(
            select(t.bootstrap_intent).where(
                t.bootstrap_intent.c.actor_id == actor.id,
                t.bootstrap_intent.c.command_key == ctx.idempotency_key,
            )
        ).first()
        if saved is None:
            return None
        target = Target(
            owner=saved.owner_login, name=saved.name, visibility=saved.visibility, branch=saved.default_branch
        )
        expected = consent_digest(
            saved.preview_digest, target, saved.seed_digest, tuple(saved.allowed_operations)
        )
        same = (
            body.template == saved.template_id
            and body.version == saved.template_version
            and body.profile == saved.profile
            and body.options == saved.options
            and body.target == target
            and body.consentDigest == expected
            and body.allowedOperations == tuple(saved.allowed_operations)
        )
        return _recorded(saved.id) if same else Conflict("idempotency_conflict")

    def handle(conn: Connection):
        if preparation_error is not None:
            raise preparation_error
        assert prepared is not None
        current, path, content, digest = prepared
        expected = consent_digest(current.digest, body.target, digest, body.allowedOperations)
        if body.consentDigest != expected:
            return Blocked(("consent_changed",))
        if current.creation == "off":
            return Blocked(("bootstrap_off",))
        if set(body.allowedOperations) != set(OPERATIONS) or len(body.allowedOperations) != len(OPERATIONS):
            return Blocked(("consent_changed",))
        identifier = uuid.uuid4().hex
        created = conn.scalar(
            pg_insert(t.bootstrap_intent)
            .values(
                id=identifier,
                template_id=body.template,
                template_version=body.version,
                profile=body.profile,
                options=body.options,
                preview_digest=current.digest,
                owner_login=body.target.owner,
                name=body.target.name,
                visibility=body.target.visibility,
                default_branch=body.target.branch,
                seed_path=path,
                seed_digest=digest,
                seed_size=len(content.encode()),
                allowed_operations=body.allowedOperations,
                actor_id=actor.id,
                command_key=ctx.idempotency_key,
                status="agreed",
            )
            .on_conflict_do_nothing()
            .returning(t.bootstrap_intent.c.id)
        )
        if created is None:
            return Blocked(("target_taken",))
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="bootstrap_agreed",
                detail={"intent_id": identifier, "preview_digest": current.digest},
            )
        )
        return _recorded(identifier)

    return run_command(ctx, "bootstrap-intent", "bootstrap", body, handle, replay=replay)


@router.get("/intents/{intent_id}", response_model=IntentView)
def intent(intent_id: str, request: Request, actor: Annotated[Actor, Depends(require_actor)]) -> IntentView:
    owner(actor)
    if "\x00" in intent_id:
        raise ApiError(404, "not_found", "Not found")
    with request.app.state.engine.connect() as conn:
        saved = conn.execute(select(t.bootstrap_intent).where(t.bootstrap_intent.c.id == intent_id)).first()
        if saved is None:
            raise ApiError(404, "not_found", "Not found")
        operations = conn.execute(
            select(t.bootstrap_operation).where(t.bootstrap_operation.c.intent_id == intent_id)
        ).all()
        states = {op.kind: op.status for op in operations}
        receipts = {op.kind: op.receipt or {} for op in operations if op.status == "confirmed"}
        linked = conn.execute(
            select(
                t.bootstrap_link.c.project_id,
                t.bootstrap_link.c.request_id,
                t.repository_binding.c.status,
                t.repository_binding.c.remote_sha,
            )
            .outerjoin(
                t.repository_binding, t.repository_binding.c.project_id == t.bootstrap_link.c.project_id
            )
            .where(t.bootstrap_link.c.intent_id == intent_id)
        ).first()
    repository: Literal["none", "checking", "ready", "failed"] = "none"
    if linked is not None and linked.status is not None:
        if linked.status == "ready":
            repository = "ready"
        elif linked.status in ("registered", "checking", "cloning", "syncing"):
            repository = "checking"
        else:
            repository = "failed"
    seed_commit = receipts.get(OPERATIONS[1], {}).get("commit_sha")
    return IntentView(
        id=saved.id,
        status=saved.status,
        target=Target(
            owner=saved.owner_login, name=saved.name, visibility=saved.visibility, branch=saved.default_branch
        ),
        operations=tuple(
            BootstrapOperationView(code=op, status=states.get(op)) for op in saved.allowed_operations
        ),
        stopCode=saved.stop_code,
        repositoryUrl=(
            f"https://github.com/{saved.owner_login}/{saved.name}"
            if receipts.get(OPERATIONS[0], {}).get("repository_id")
            else None
        ),
        seedCommit=seed_commit,
        projectId=linked.project_id if linked else None,
        requestId=linked.request_id if linked else None,
        repository=repository,
        baseMatchesSeed=(
            linked.remote_sha == seed_commit
            if linked is not None and linked.remote_sha is not None and seed_commit is not None
            else None
        ),
    )
