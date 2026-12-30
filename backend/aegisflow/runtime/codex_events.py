"""Đọc lời từ chối của nhà cung cấp trong JSONL của Codex."""

import json
import re
from datetime import UTC, datetime, timedelta

from aegisflow.runtime.refusal import Refusal

# Chỉ so phần đầu: CLI nối thêm nội dung trả về, url, cf-ray và request id vào sau.
_REFUSALS = (
    ("unexpected status 401 Unauthorized: ", Refusal(kind="auth", source="codex_auth")),
    ("unexpected status 403 Forbidden: ", Refusal(kind="auth", source="codex_auth")),
    (
        "exceeded retry limit, last status: 429 Too Many Requests",
        Refusal(kind="rate_limit", source="codex_rate_limit"),
    ),
    ("Quota exceeded. Check your plan and billing details.", Refusal(kind="quota", source="codex_quota")),
    ("You’ve hit your usage limit", Refusal(kind="quota", source="codex_quota")),
)

_RESET = re.compile(
    r"(?:"
    r"(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?) (?P<day>\d{1,2})(?:st|nd|rd|th), "
    r"(?P<year>\d{4}) "
    r")?"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2}) (?P<period>AM|PM)\."
)
_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("Jan", "January"),
            ("Feb", "February"),
            ("Mar", "March"),
            ("Apr", "April"),
            ("May",),
            ("Jun", "June"),
            ("Jul", "July"),
            ("Aug", "August"),
            ("Sep", "September"),
            ("Oct", "October"),
            ("Nov", "November"),
            ("Dec", "December"),
        ),
        1,
    )
    for name in names
}


def _reset_time(message: str, now: datetime | None) -> datetime | None:
    marker = "try again at "
    if marker not in message:
        return None
    match = _RESET.fullmatch(message.rsplit(marker, 1)[1])
    if match is None:
        return None
    values = match.groupdict()
    hour = int(values["hour"])
    minute = int(values["minute"])
    if hour > 12 or minute > 59:
        return None
    if values["period"] == "PM" and hour != 12:
        hour += 12
    elif values["period"] == "AM" and hour == 12:
        hour = 0
    if values["month"] is None:
        current = now or datetime.now(UTC)
        result = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if result < current - timedelta(minutes=1):
            result += timedelta(days=1)
        return result
    try:
        return datetime(
            int(values["year"]),
            _MONTHS[values["month"]],
            int(values["day"]),
            hour,
            minute,
            tzinfo=UTC,
        )
    except (KeyError, ValueError):
        return None


def codex_refusal(stdout: bytes, now: datetime | None = None) -> Refusal | None:
    for line in stdout.split(b"\n"):
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "error":
            message = event.get("message")
        elif event.get("type") == "turn.failed" and isinstance(event.get("error"), dict):
            message = event["error"].get("message")
        else:
            continue
        if not isinstance(message, str):
            continue
        for prefix, refusal in _REFUSALS:
            if message.startswith(prefix):
                if refusal.source == "codex_quota":
                    return refusal.model_copy(update={"resets_at": _reset_time(message, now)})
                return refusal
    return None
