"""Tải blob đã kiểm tra và đọc metadata artifact."""

import hashlib
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from starlette.responses import Response

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import missing
from aegisflow.api.design_diagrams import router as diagram_router
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import ARTIFACT_KINDS, MAX_ARTIFACT_BYTES, ArtifactEnvelope, ArtifactError
from aegisflow.db import tables
from aegisflow.db.engine import etag_of

router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"


def _valid(*values: str) -> None:
    if any("\x00" in value for value in values):
        raise missing()


@router.get(_PREFIX + "/artifacts/{artifact_id}")
def download_artifact(
    project_id: str, artifact_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
):
    _valid(project_id, artifact_id)
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        row = conn.execute(
            select(tables.artifact).where(
                tables.artifact.c.project_id == project_id, tables.artifact.c.id == artifact_id
            )
        ).first()
        if row is None:
            raise missing()
    try:
        with BlobStore(http.app.state.settings.data_dir).open(row.blob_sha256) as handle:
            data = handle.read(MAX_ARTIFACT_BYTES + 1)
        if (
            len(data) != row.size_bytes
            or len(data) > MAX_ARTIFACT_BYTES
            or hashlib.sha256(data).hexdigest() != row.blob_sha256
        ):
            raise ArtifactError("artifact_corrupt")
    except (ArtifactError, OSError, ValueError):
        raise ApiError(409, "artifact_corrupt", "Artifact is corrupt") from None
    filename = "-".join(re.sub(r"[^a-z0-9_-]", "_", value.lower()) for value in (row.kind, row.id))
    return Response(
        data,
        media_type="application/json" if row.kind in ARTIFACT_KINDS else "application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store",
        },
    )


@router.get(_PREFIX + "/requests/{request_id}/artifacts")
def list_artifacts(
    project_id: str,
    request_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
):
    _valid(project_id, request_id)
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        if (
            conn.scalar(
                select(tables.request.c.id).where(
                    tables.request.c.project_id == project_id, tables.request.c.id == request_id
                )
            )
            is None
        ):
            raise missing()
        rows, next_cursor = page(
            conn,
            select(tables.artifact).where(
                tables.artifact.c.project_id == project_id, tables.artifact.c.request_id == request_id
            ),
            tables.artifact.c.created_at,
            tables.artifact.c.id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
        items = []
        for row in rows:
            envelope = ArtifactEnvelope.model_validate(
                {name: row._mapping[name] for name in ArtifactEnvelope.model_fields}
            )
            items.append(
                {
                    "data": envelope.model_dump(mode="json"),
                    "revision": row.revision,
                    "etag": etag_of(row.id, row.revision),
                    "sizeBytes": row.size_bytes,
                    "mediaType": row.media_type,
                }
            )
        return {"items": items, "nextCursor": next_cursor}


router.include_router(diagram_router)
