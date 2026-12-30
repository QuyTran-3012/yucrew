"""Route tính từ cấu hình runtime hiện tại."""

from typing import Any

from aegisflow.contracts.base import Contract
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.selector import RouteCode
from aegisflow.settings import Settings


class StageRoute(Contract):
    id: str
    label: str
    cli: str
    model: str | None
    account: "RouteAccount | None"
    reason: RouteCode | None


class RouteAccount(Contract):
    id: str
    label: str
    status: str


def stage_routes(
    registry: Registry, settings: Settings, profiles: Any, accounts: Any, policy: EnginePolicy
) -> tuple[StageRoute, ...]:
    def model(cli: str | None, tier: str) -> str | None:
        if cli is None:
            return None
        try:
            return settings.model_for(cli, tier)
        except ValueError:
            return None

    routes = []
    by_id = {account.id: account for account in accounts}

    def account(cli: str | None) -> RouteAccount | None:
        if cli is None:
            return None
        account_id = policy.account_for(cli)
        if account_id is None:
            return None
        row = by_id.get(account_id)
        provider = {"claude": "anthropic", "codex": "openai"}.get(cli)
        if row is None or row.provider != provider:
            return RouteAccount(id=account_id, label="", status="missing")
        return RouteAccount(id=row.id, label=row.label, status=row.status)

    for identifier, stage in registry.stages.items():
        if stage.kind != "llm" or stage.cli is None or stage.model_tier is None:
            continue
        routes.append(
            StageRoute(
                id=identifier,
                label=stage.label,
                cli=stage.cli.default,
                model=model(stage.cli.default, stage.model_tier),
                account=account(stage.cli.default),
                reason=None,
            )
        )
    return tuple(routes)
