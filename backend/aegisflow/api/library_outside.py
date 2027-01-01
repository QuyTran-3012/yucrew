"""Gói mà plan đã duyệt chọn nhưng Library đang dùng chưa có kiến thức."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, ValidationError
from sqlalchemy import Connection, Select, and_, insert, or_, select
from sqlalchemy.dialects.postgresql import insert as upsert

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, check_version, run_command
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.library import Reader, _active, _content, _owner
from aegisflow.api.library_commands import _answer, _stored
from aegisflow.api.secret_filter import find_secrets
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import OutsideLibrary
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.library import lifecycle
from aegisflow.library.packages import Package, known_packages, normal
from aegisflow.manager.plan_approval import approved_plans

router = APIRouter()
Ecosystem = Literal["npm", "pypi", "cargo", "stack"]
_USES = 20


class OutsideUse(Contract):
    projectId: str
    projectName: str
    requestId: str
    requestKey: str


class OutsideProject(Contract):
    projectId: str
    projectName: str


class OutsidePackage(Contract):
    ecosystem: Ecosystem
    name: str
    purpose: str | None
    firstAt: datetime | None
    uses: tuple[OutsideUse, ...]
    usesTotal: int
    projects: tuple[OutsideProject, ...]
    state: Literal["open", "set_aside", "existing"]
    reason: str | None
    revision: int
    etag: str


class OutsidePackagesView(Contract):
    packages: tuple[OutsidePackage, ...]
    open: int
    canChange: bool


class OutsideTarget(Contract):
    ecosystem: Ecosystem
    name: Annotated[str, Field(strict=True, min_length=1, max_length=1201)]
    revision: Annotated[int, Field(strict=True, ge=0)]


class SetAsideBody(OutsideTarget):
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=300, pattern=r"\S")]


class OutsideRevision(Contract):
    revision: int


class OutsideRecorded(Contract):
    kind: Literal["recorded"]
    value: OutsideRevision


def _object(package: Package) -> str:
    return f"outside:{package[0]}:{package[1]}"


def _known(conn: Connection, http: Request) -> set[Package]:
    policy = _active(conn, http)
    if policy is None:
        return set()
    row = conn.execute(
        select(t.library_release).where(t.library_release.c.digest == policy.library_digest)
    ).first()
    return known_packages(tuple(s.metadata for s in _content(row, policy.library_digest).stacks))


def _planned_query(actor: Actor) -> Select:
    """Truy vấn chung cho gói và stack, phạm vi theo thành viên project."""
    a, p, r, member = t.approval, t.plan, t.request, t.project_member
    return (
        select(
            a.c.id.label("approval_id"),
            p.c.payload["outside_library"].label("entries"),
            a.c.decided_at,
            r.c.id.label("request_id"),
            r.c.key,
            r.c.outside_stack_choice,
            t.project.c.id.label("project_id"),
            t.project.c.name.label("project_name"),
        )
        .select_from(a)
        .join(
            p,
            and_(
                p.c.project_id == a.c.project_id,
                p.c.request_id == a.c.request_id,
                p.c.version == a.c.revision,
            ),
        )
        .join(r, and_(r.c.project_id == a.c.project_id, r.c.id == a.c.request_id))
        .join(t.project, t.project.c.id == a.c.project_id)
        .join(member, and_(member.c.project_id == a.c.project_id, member.c.actor_id == actor.id))
        .where(
            a.c.gate == "plan",
            a.c.decision == "approved",
            a.c.active,
            or_(
                p.c.payload.has_key("outside_library"),
                r.c.outside_stack_choice["choice"].astext == "continue",
            ),
        )
        .order_by(a.c.decided_at.desc(), a.c.id.desc())
    )


def _planned(conn: Connection, actor: Actor) -> dict[Package, list[tuple[Any, str]]]:
    """Gói từng plan còn hiệu lực duyệt, plan mới nhất trước."""
    rows = conn.execute(_planned_query(actor)).all()
    accepted = approved_plans(conn, tuple({(row.project_id, row.request_id) for row in rows}))
    result: dict[Package, list[tuple[Any, str]]] = {}
    for row in rows:
        current = accepted.get((row.project_id, row.request_id))
        if current is None or current.approval.id != row.approval_id:
            continue
        for raw in row.entries or ():
            try:
                entry = OutsideLibrary.model_validate(raw)
                package = (entry.ecosystem, normal(entry.ecosystem, entry.name))
            except (ValidationError, ValueError):
                continue
            uses = result.setdefault(package, [])
            if all((use.project_id, use.request_id) != (row.project_id, row.request_id) for use, _ in uses):
                uses.append((row, entry.purpose))
        choice = row.outside_stack_choice
        if choice and choice.get("digest") == current.plan.digest and choice.get("choice") == "continue":
            for stack in choice.get("stacks", ()):
                package = ("stack", stack["name"] + " " + stack["version"])
                uses = result.setdefault(package, [])
                if all(
                    (use.project_id, use.request_id) != (row.project_id, row.request_id) for use, _ in uses
                ):
                    uses.append((row, stack["reason"]))
    return result


def _existing(conn: Connection, actor: Actor) -> dict[Package, list[Any]]:
    """Gói có sẵn trong commit gốc của project đã xác nhận stack."""
    r, scan, member, bound = (
        t.repository_binding,
        t.project_library_scan,
        t.project_member,
        t.project_library_binding,
    )
    rows = conn.execute(
        select(
            scan.c.proposal["packages"].label("packages"),
            t.project.c.id.label("project_id"),
            t.project.c.name.label("project_name"),
        )
        .select_from(scan)
        .join(
            r,
            and_(
                r.c.project_id == scan.c.project_id,
                r.c.id == scan.c.repository_id,
                r.c.epoch == scan.c.repository_epoch,
                r.c.remote_sha == scan.c.base_sha,
            ),
        )
        .join(bound, bound.c.project_id == scan.c.project_id)
        .join(t.project, t.project.c.id == scan.c.project_id)
        .join(member, and_(member.c.project_id == scan.c.project_id, member.c.actor_id == actor.id))
        .where(
            r.c.archived_at.is_(None),
            r.c.status == "ready",
            scan.c.proposal.has_key("packages"),
        )
        .order_by(t.project.c.name, t.project.c.id)
    )
    result: dict[Package, list[Any]] = {}
    for row in rows:
        for entry in row.packages:
            result.setdefault((entry["ecosystem"], entry["name"]), []).append(row)
    return result


def _packages(conn: Connection, http: Request, actor: Actor) -> dict[Package, OutsidePackage]:
    known = _known(conn, http)
    planned, existing = _planned(conn, actor), _existing(conn, actor)
    aside = {(row.ecosystem, row.name): row for row in conn.execute(select(t.outside_package))}
    result: dict[Package, OutsidePackage] = {}
    for package in sorted((planned.keys() | existing.keys()) - known):
        uses = planned.get(package, [])
        row = aside.get(package)
        revision = row.revision if row else 0
        reason = row.reason if row and uses else None
        projects = {
            item.project_id: item.project_name
            for item in (*(use for use, _ in uses), *existing.get(package, ()))
        }
        result[package] = OutsidePackage.model_validate(
            {
                "ecosystem": package[0],
                "name": package[1],
                "purpose": uses[0][1] if uses else None,
                "firstAt": uses[-1][0].decided_at if uses else None,
                "uses": [
                    OutsideUse(
                        projectId=use.project_id,
                        projectName=use.project_name,
                        requestId=use.request_id,
                        requestKey=use.key,
                    )
                    for use, _ in uses[:_USES]
                ],
                "usesTotal": len(uses),
                "projects": [
                    OutsideProject(projectId=id_, projectName=name)
                    for id_, name in sorted(projects.items(), key=lambda item: (item[1], item[0]))
                ],
                "state": "existing" if not uses else "set_aside" if reason else "open",
                "reason": reason,
                "revision": revision,
                "etag": etag_of(_object(package), revision),
            }
        )
    return result


@router.get("/api/v1/library/outside")
def outside_packages(http: Request, actor: Reader) -> OutsidePackagesView:
    with http.app.state.engine.connect() as conn:
        packages = tuple(_packages(conn, http, actor).values())
    return OutsidePackagesView(
        packages=packages,
        open=sum(p.state == "open" for p in packages),
        canChange=actor.kind == "owner",
    )


def _change(body: OutsideTarget, reason: str | None, http: Request, actor: Actor) -> Response:
    _owner(actor)
    try:
        package = (
            body.ecosystem,
            body.name if body.ecosystem == "stack" else normal(body.ecosystem, body.name),
        )
    except ValueError:
        raise missing() from None
    if reason is not None and find_secrets(reason.encode()):
        raise ApiError(422, "invalid_request", "The reason looks like a secret")
    ctx = _context(None, http, actor)
    resource = ("set-aside:" if reason is not None else "bring-back:") + _object(package)
    fingerprint = _fingerprint(resource, body, ctx.if_match)

    def replay(conn: Connection):
        data = _stored(conn, actor, ctx.idempotency_key)
        if data is None:
            return None
        if data["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        return Recorded(data["value"])

    def handle(conn: Connection):
        lifecycle._lock(conn)
        current = _packages(conn, http, actor).get(package)
        if current is None or current.state == "existing":
            raise missing()
        if failure := check_version(
            _object(package), current.revision, if_match=ctx.if_match, seen_revision=body.revision
        ):
            return failure
        if (current.state == "set_aside") == (reason is not None):
            return Conflict("invalid_request")
        values = {"reason": reason, "revision": current.revision + 1, "changed_by": actor.id}
        conn.execute(
            upsert(t.outside_package)
            .values(ecosystem=package[0], name=package[1], **values)
            .on_conflict_do_update(
                index_elements=[t.outside_package.c.ecosystem, t.outside_package.c.name], set_=values
            )
        )
        value = {"revision": current.revision + 1}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="library.command",
                detail={
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "value": value,
                    "resource": resource,
                    "reason": reason,
                },
            )
        )
        return Recorded(value)

    return run_command(ctx, "library-command", resource, body, handle, replay=replay)


@router.post("/api/v1/library/outside/set-aside", responses=_answer(OutsideRecorded))
def set_aside(body: SetAsideBody, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _change(body, body.reason.strip(), http, actor)


@router.post("/api/v1/library/outside/bring-back", responses=_answer(OutsideRecorded))
def bring_back(body: OutsideTarget, http: Request, actor: Annotated[Actor, Depends(writer)]) -> Response:
    return _change(body, None, http, actor)
