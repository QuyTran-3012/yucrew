"""Danh sách dịch vụ được phép quản lý."""

from typing import Literal

ServiceId = Literal["database", "api", "web", "proxy", "worker", "timer", "preview"]
SERVICES: tuple[ServiceId, ...] = ("database", "api", "web", "proxy", "worker", "timer", "preview")
