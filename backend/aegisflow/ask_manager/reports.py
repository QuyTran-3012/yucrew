"""Tạo báo cáo từ các hàm chỉ đọc cố định."""

from datetime import date, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.engine import Connection

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import access, history
from aegisflow.db import tables as t

PLANS = {
    "day": (
        ("cost_summary", {"days": 1, "by": "project"}),
        ("list_decisions", {"days": 1}),
        ("list_failures", {"days": 1}),
        ("list_requests", {"waiting_for_owner": True}),
    ),
    "week": (
        ("cost_summary", {"days": 7, "by": "day"}),
        ("list_failures", {"days": 7}),
        ("fleet_stats", {}),
        ("list_requests", {"waiting_for_owner": True}),
    ),
    "request": (("get_request", {}), ("list_decisions", {"days": 30})),
}
TITLES = {
    "cost_summary": ("Cost", "Chi phí"),
    "list_decisions": ("Decisions", "Quyết định"),
    "list_failures": ("Failures", "Lỗi"),
    "list_requests": ("Waiting for owner", "Đang chờ chủ dự án"),
    "fleet_stats": ("Fleet", "Đội ngũ"),
    "get_request": ("Request", "Request"),
}


def create(
    conn: Connection,
    actor_id: str,
    key_digest: str,
    *,
    kind: Literal["day", "week", "request"],
    project_id: str | None,
    request_key: str | None,
    language: Literal["en", "vi"],
    today: date,
    now: datetime | None = None,
) -> history.Asked:
    if (
        kind not in PLANS
        or language not in ("en", "vi")
        or (kind == "request") != (request_key is not None)
        or (kind == "request" and project_id is None)
        or (request_key is not None and (not request_key or "\x00" in request_key))
    ):
        raise ApiError(422, "invalid_question", "Invalid question")
    access.resolve(conn, actor_id, project_id)
    request_id = None
    if request_key is not None:
        request_id = conn.scalar(
            select(t.request.c.id).where(t.request.c.project_id == project_id, t.request.c.key == request_key)
        )
        if request_id is None:
            raise ApiError(404, "not_found", "Not found")
    labels = {
        "day": ("Daily report", "Báo cáo ngày"),
        "week": ("Weekly report", "Báo cáo tuần"),
        "request": (f"Report for {request_key}", f"Báo cáo {request_key}"),
    }
    question = history.NewQuestion(text=labels[kind][language == "vi"], kind="report", language=language)
    report = dict(
        kind=kind,
        project_id=project_id,
        request_id=request_id,
        period_start=today - timedelta(days=6 if kind == "week" else 0),
        period_end=today,
    )
    return history.start(conn, actor_id, key_digest, project_id, "manager", question, now, report=report)
