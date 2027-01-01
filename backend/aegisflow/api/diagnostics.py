"""Owner-visible diagnostic text assembled only from operational allowlisted fields."""

import platform
import re
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import Field
from sqlalchemy import func, select, text

from aegisflow.admin.backup import product_version
from aegisflow.api.accounts import Owner
from aegisflow.api.errors import ApiError
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.ops.services import SERVICES

router = APIRouter()
_SAFE_VERSION = re.compile(r"^\d+(?:\.\d+){1,3}$")


class DiagnosticsResponse(Contract):
    text: str
    created_at: datetime = Field(alias="createdAt")


def _value(value: object, unknown: str) -> str:
    if isinstance(value, str) and _SAFE_VERSION.fullmatch(value):
        return value
    return unknown


def _error_code(value: object) -> str:
    return value if isinstance(value, str) and value in {item.value for item in ErrorKind} else "other"


def _counts(conn, table, column) -> str:
    rows = conn.execute(
        select(column, func.count()).select_from(table).group_by(column).order_by(column)
    ).all()
    return ", ".join(f"{state}: {count}" for state, count in rows) if rows else ""


def _build_text(conn, request: Request, lang: Literal["vi", "en"], now: datetime) -> str:
    vi = lang == "vi"
    unknown = "Chưa rõ" if vi else "not known"
    no_data = "Chưa có số liệu" if vi else "No data"
    report_row = conn.execute(select(t.system_status.c.report, t.system_status.c.checked_at)).one_or_none()
    report = report_row.report if report_row else {}
    checked_at = report_row.checked_at if report_row else None
    if not isinstance(report, dict):
        report = {}

    try:
        version = product_version() or unknown
    except (OSError, ValueError):
        version = unknown
    revision = conn.scalar(text("SELECT version_num FROM alembic_version LIMIT 1")) or "base"
    system_name = platform.system() or unknown
    architecture = platform.machine() or unknown
    docker = _value(report.get("dockerVersion"), unknown)
    compose = _value(report.get("composeVersion"), unknown)
    if vi:
        lines = [
            "Gói chẩn đoán YuCrew",
            f"Ứng dụng: YuCrew {version}",
            f"Bản migration: {revision}",
            f"Nền tảng: {system_name} {architecture}",
            f"Docker Engine: {docker} · Compose {compose}",
        ]
    else:
        lines = [
            "YuCrew diagnostic package",
            f"App: YuCrew {version}",
            f"Migration revision: {revision}",
            f"Platform: {system_name} {architecture}",
            f"Docker Engine: {docker} · Compose {compose}",
        ]

    reported_services = report.get("services")
    if not isinstance(reported_services, list):
        reported_services = []
    service_rows = {item.get("id"): item for item in reported_services if isinstance(item, dict)}
    service_lines = []
    for service in SERVICES:
        item = service_rows.get(service, {})
        state = item.get("state")
        if state not in ("running", "starting", "stopping", "stopped", "failed", "missing"):
            state = unknown
        service_lines.append(f"{service}: {state}")
    # Trạng thái mọi dịch vụ đến từ cùng một lần kiểm, nên chỉ có một mốc tuổi.
    age = max(0, int((now - checked_at).total_seconds())) if checked_at else None
    if vi:
        seen = f"kiểm {age} giây trước" if age is not None else f"lần kiểm: {unknown}"
        lines.append(f"Dịch vụ ({seen}): " + "; ".join(service_lines))
    else:
        seen = f"checked {age} s ago" if age is not None else f"last check: {unknown}"
        lines.append(f"Services ({seen}): " + "; ".join(service_lines))

    from aegisflow.effective_settings import run_values

    run_modes = run_values(conn, request.app.state.settings)
    modes = ", ".join(
        f"{key}: {run_modes[key]}" for key in ("execution", "github", "dependencies", "bootstrap", "merge")
    )
    lines.append(("Chế độ chạy: " if vi else "Run modes: ") + modes)

    profiles = conn.execute(
        select(t.runtime_profile.c.cli, t.runtime_profile.c.cli_version, t.runtime_profile.c.status).order_by(
            t.runtime_profile.c.cli, t.runtime_profile.c.cli_version, t.runtime_profile.c.id
        )
    ).all()
    cli_lines = []
    for cli in ("claude", "codex"):
        matching = [row for row in profiles if row.cli == cli]
        if matching:
            cli_lines.extend(f"{cli}: {_value(row.cli_version, unknown)} ({row.status})" for row in matching)
        else:
            cli_lines.append(f"{cli}: {unknown} ({unknown})")
    lines.append(("CLI và chứng nhận: " if vi else "CLI certification: ") + "; ".join(cli_lines))

    for title, table in (("requests", t.request), ("stages", t.stage_run), ("accounts", t.runtime_account)):
        counts = _counts(conn, table, table.c.status)
        label = (
            {"requests": "Yêu cầu", "stages": "Giai đoạn", "accounts": "Tài khoản"}[title]
            if vi
            else title.capitalize()
        )
        lines.append(f"{label}: {counts or no_data}")

    last = func.max(func.coalesce(t.attempt.c.ended_at, t.attempt.c.started_at)).label("last")
    attempts = conn.execute(
        select(t.attempt.c.error_kind, t.stage_run.c.stage_id, last, func.count().label("times"))
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.request_id == t.attempt.c.request_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(t.attempt.c.outcome == "failed", t.attempt.c.error_kind.is_not(None))
        .group_by(t.attempt.c.error_kind, t.stage_run.c.stage_id)
        .order_by(last.desc(), t.attempt.c.error_kind, t.stage_run.c.stage_id)
        .limit(20)
    ).all()
    stage_ids = request.app.state.registry.stages
    error_lines = []
    for row in attempts:
        code = _error_code(row.error_kind)
        stage = row.stage_id if row.stage_id in stage_ids else unknown
        error_lines.append(f"{code} · {stage} · {row.last.isoformat()} · {row.times}")
    lines.append(
        (
            "Lỗi gần đây (mã · giai đoạn · thời gian · số lần): "
            if vi
            else "Recent errors (code · stage · time · count): "
        )
        + ("; ".join(error_lines) or no_data)
    )

    lines.extend(
        (
            "Thư mục cài đặt: [ĐÃ CHE]" if vi else "Install directory: [MASKED]",
            "Repository: [ĐÃ CHE]" if vi else "Repository: [MASKED]",
            "Tài khoản: [ĐÃ CHE]" if vi else "Accounts: [MASKED]",
            "API key: [ĐÃ CHE]" if vi else "API key: [MASKED]",
            "Nội dung request gần nhất: [ĐÃ LƯỢC]" if vi else "Most recent request content: [OMITTED]",
            "Mã nguồn và prompt: [ĐÃ LƯỢC]" if vi else "Source code and prompts: [OMITTED]",
        )
    )
    return "\n".join(lines)


@router.get("/api/v1/diagnostics", response_model=DiagnosticsResponse)
def diagnostics(
    request: Request,
    response: Response,
    actor: Owner,
    lang: Literal["vi", "en"] = "vi",
) -> DiagnosticsResponse:
    del actor
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(UTC)
    with request.app.state.engine.connect() as conn:
        content = _build_text(conn, request, lang, now)
    if len(content.encode("utf-8")) > 64 * 1024:
        raise ApiError(500, "diagnostic_too_large", "Diagnostic package exceeded its size limit")
    return DiagnosticsResponse(text=content, createdAt=now)
