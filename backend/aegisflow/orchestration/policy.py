"""Các mốc thời gian của worker, tính bằng giây."""

from pydantic import Field, PositiveInt

from aegisflow.contracts.base import Contract, Sha256


class EnginePolicy(Contract):
    select_accounts: bool = Field(default=False, exclude_if=lambda value: not value)
    model_defaults: tuple[tuple[str, str, str], ...] = Field(default=(), exclude_if=lambda value: not value)
    account_ids: tuple[tuple[str, str], ...] = ()
    follow_base: bool = False
    # Version prompt và cấu hình mà tiến trình này đã nạp; None khi không xác định được.
    subject_version: Sha256 | None = None
    heartbeat_s: PositiveInt = 10
    lease_ttl_s: PositiveInt = 45
    backoff_s: PositiveInt = 5
    worker_lost_s: PositiveInt = 60
    unclaimed_s: PositiveInt = 300

    def account_for(self, cli: str) -> str | None:
        return next((account_id for name, account_id in self.account_ids if name == cli), None)
