"""Chính sách ngân sách theo ngày địa phương."""

from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator

from aegisflow.contracts.base import Contract

Positive = Annotated[int, Field(strict=True, gt=0)]


class BudgetPolicy(Contract):
    project_day_tokens: Positive = 2_000_000
    global_day_tokens: Positive = 4_000_000
    timezone: str = "Asia/Ho_Chi_Minh"
    alert_percent: Annotated[int, Field(strict=True, gt=0, le=100)] = 80
    pending_incident_hours: Positive = 24

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("invalid timezone") from error
        return value


def day_of(policy: BudgetPolicy, at: datetime) -> str:
    if at.utcoffset() is None:
        raise ValueError("timezone required")
    return at.astimezone(ZoneInfo(policy.timezone)).date().isoformat()
