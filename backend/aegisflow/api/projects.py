"""Tạo project độc lập và phát lại kết quả từ audit."""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import Connection, select, update

from aegisflow.admin.owner import create_project_rows
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, run_command
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t

router = APIRouter()


class CreateProjectBody(Contract):
    name: Annotated[str, Field(pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")]


@router.post("/api/v1/projects", status_code=201)
def create_project(
    body: CreateProjectBody, request: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    ctx = _context(None, request, actor)
    fingerprint = _fingerprint("project:create", body, ctx.if_match)
    key = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key])).hexdigest()

    def replay(conn: Connection):
        saved = conn.execute(
            select(t.audit_log.c.project_id, t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "project.create",
                t.audit_log.c.detail["command_key"].astext == key,
            )
        ).first()
        if saved is None:
            return None
        if saved.detail["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        return Recorded({"projectId": saved.project_id}, status=201)

    def handle(conn: Connection):
        project_id = create_project_rows(conn, body.name.strip(), actor.id)
        conn.execute(
            update(t.audit_log)
            .where(t.audit_log.c.project_id == project_id, t.audit_log.c.action == "project.create")
            .values(detail={"command_key": key, "fingerprint": fingerprint})
        )
        return Recorded({"projectId": project_id}, status=201)

    return run_command(ctx, "create-project", "project:create", body, handle, replay=replay)
