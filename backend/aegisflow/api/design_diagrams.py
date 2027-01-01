"""Vẽ bản thiết kế đã lưu, ngoài giao dịch và không đổi trạng thái duyệt."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from starlette.responses import HTMLResponse

from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables
from aegisflow.diagrams.store import load_design, read_result
from aegisflow.runtime.design_diagram import FRAME_CSP, DiagramError, to_candidates

router = APIRouter()


@router.get(
    "/api/v1/projects/{project_id}/artifacts/{artifact_id}/diagrams/{kind}",
    response_class=HTMLResponse,
)
def diagram(
    project_id: str,
    artifact_id: str,
    kind: Literal["architecture", "erd"],
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    language: Literal["en", "vi"] = "en",
) -> HTMLResponse:
    if any("\x00" in value for value in (project_id, artifact_id)):
        raise ApiError(404, "not_found", "Not found")
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        row = conn.execute(
            select(tables.artifact).where(
                tables.artifact.c.project_id == project_id,
                tables.artifact.c.id == artifact_id,
                tables.artifact.c.kind == "system_design",
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", "Not found")
    settings = http.app.state.settings
    try:
        design = load_design(settings.data_dir, row.blob_sha256, row.size_bytes)
    except (ArtifactError, OSError, ValueError):
        raise ApiError(409, "artifact_corrupt", "Artifact is corrupt") from None
    candidate = to_candidates(design, language=language).get(kind)
    if candidate is None:
        raise ApiError(409, "diagram_no_data", "No diagram data")
    if settings.diagram_image is None:
        raise ApiError(409, "diagram_image_missing", "Diagram renderer is unavailable")
    try:
        result = read_result(settings.data_dir, row.blob_sha256, settings.diagram_image, kind, language)
    except DiagramError as error:
        raise ApiError(409, error.code, "Diagram is unavailable") from None
    if result is None:
        raise ApiError(409, "diagram_busy", "Diagram renderer is busy")
    if result.error is not None:
        raise ApiError(409, result.error, "Diagram is unavailable")
    return HTMLResponse(
        result.html,
        headers={
            "Content-Security-Policy": FRAME_CSP + "; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
