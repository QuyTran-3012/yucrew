"""Ảnh đã được request tham chiếu."""

import hashlib
import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from starlette.responses import Response

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables as t
from aegisflow.design.errors import DesignRejected
from aegisflow.design.shots import read_shot

router = APIRouter()


def _names(kind: str, content: object, digest: str) -> bool:
    if not isinstance(content, dict):
        return False
    entries = content.get("screenshots" if kind == "design_check" else "routes")
    if not isinstance(entries, (list, tuple)):
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        image = entry if kind == "design_check" else entry.get("screenshot")
        if isinstance(image, dict) and image.get("sha256") == digest:
            return True
    return False


@router.get(
    "/api/v1/projects/{project_id}/requests/{request_id}/images/{sha256}",
    response_class=Response,
    responses={200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}}},
)
def image(
    project_id: str,
    request_id: str,
    sha256: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
):
    if (
        any("\x00" in value for value in (project_id, request_id))
        or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
    ):
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        if (
            conn.scalar(
                select(t.request.c.id).where(
                    t.request.c.project_id == project_id, t.request.c.id == request_id
                )
            )
            is None
        ):
            raise missing()
        baseline = conn.execute(
            select(t.ui_baseline_image.c.size_bytes)
            .select_from(
                t.ui_baseline_image.join(
                    t.ui_baseline,
                    (t.ui_baseline_image.c.project_id == t.ui_baseline.c.project_id)
                    & (t.ui_baseline_image.c.baseline_id == t.ui_baseline.c.id),
                )
            )
            .where(
                t.ui_baseline.c.project_id == project_id,
                t.ui_baseline.c.request_id == request_id,
                t.ui_baseline_image.c.sha256 == sha256,
            )
        ).first()
        archive = None
        if baseline is None:
            rows = conn.execute(
                select(
                    t.artifact.c.kind,
                    t.artifact.c.content,
                    t.artifact.c.stage_run_id,
                    t.artifact.c.attempt_id,
                    t.artifact.c.blob_sha256,
                ).where(
                    t.artifact.c.project_id == project_id,
                    t.artifact.c.request_id == request_id,
                    t.artifact.c.kind.in_(("design_check", "browser_qa", "screenshots")),
                )
            ).all()
            runs = {
                (row.stage_run_id, row.attempt_id)
                for row in rows
                if _names(row.kind, row.content, sha256) and row.kind in ("design_check", "browser_qa")
            }
            archive = next(
                (
                    row.blob_sha256
                    for row in rows
                    if row.kind == "screenshots" and (row.stage_run_id, row.attempt_id) in runs
                ),
                None,
            )
            if archive is None:
                raise missing()
    store = BlobStore(http.app.state.settings.data_dir)
    try:
        if baseline is not None:
            with store.open(sha256) as handle:
                data = handle.read(8 * 1024 * 1024 + 1)
            if (
                len(data) != baseline.size_bytes
                or hashlib.sha256(data).hexdigest() != sha256
                or not data.startswith(b"\x89PNG\r\n\x1a\n")
            ):
                raise ValueError
        else:
            assert archive is not None
            with store.open(archive) as handle:
                # Các artifact giả lập không phải tar và không chứa ảnh.
                prefix = handle.read(512)
                handle.seek(0)
                if len(prefix) < 512:
                    raise missing()
                data = read_shot(handle, sha256)
            if data is None:
                raise ValueError
    except (ArtifactError, DesignRejected, OSError, ValueError):
        raise ApiError(409, "artifact_corrupt", "Artifact is corrupt") from None
    return Response(
        data,
        media_type="image/png",
        headers={
            "Content-Disposition": f'inline; filename="{sha256}.png"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": "no-store",
        },
    )
