"""Chép hoặc tải một câu trả lời dạng Markdown."""

import re
from datetime import UTC

from fastapi import APIRouter, Request
from fastapi.responses import Response

from aegisflow.api.ask_manager import Reader
from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import markdown, reading

router = APIRouter()


@router.get("/api/v1/ask-manager/questions/{identity}/markdown")
def download(identity: str, http: Request, actor: Reader) -> Response:
    with http.app.state.engine.connect() as conn:
        question = reading.question(conn, actor.id, identity)
    if question["hidden"] or question["state"] != "done" or question["answer"] is None:
        raise ApiError(409, "answer_unavailable", "Answer unavailable")
    kind = question["kind"]
    if not re.fullmatch(r"[a-z]+(?:-[a-z]+)*", kind):
        kind = "answer"
    date = question["createdAt"].astimezone(UTC).date().isoformat()
    return Response(
        markdown.render(question, http.app.state.settings.console_origin),
        media_type="text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="ask-manager-{kind}-{date}.md"',
            "Cache-Control": "no-store",
        },
    )
