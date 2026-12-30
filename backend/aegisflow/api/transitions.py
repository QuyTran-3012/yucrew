"""Tương thích ngược cho bảng chuyển request."""

from aegisflow.orchestration.transitions import REQUEST_TRANSITIONS as TRANSITIONS
from aegisflow.orchestration.transitions import next_request_status

__all__ = ("TRANSITIONS", "next_request_status")
