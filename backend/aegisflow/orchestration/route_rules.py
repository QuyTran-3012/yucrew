"""Luật route bất biến được ghim theo request."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import model_validator
from sqlalchemy import Connection, update

from aegisflow.contracts.base import Contract, FrozenMap, digest_of
from aegisflow.db.tables import request

Cli = Literal["claude", "codex"]
Tier = Literal["cheap", "strong"]


class RoleRule(Contract):
    cli: tuple[Cli, ...]
    tier: Literal["cheap", "strong", "risk"]

    @model_validator(mode="after")
    def valid_order(self) -> Self:
        if not self.cli or len(set(self.cli)) != len(self.cli):
            raise ValueError("invalid_cli_order")
        return self


class RouteRules(Contract):
    roles: FrozenMap[str, RoleRule]

    @property
    def version(self) -> str:
        return digest_of(self)


def load_rules(root: Path, stages: Mapping[str, Any]) -> RouteRules:
    from aegisflow.orchestration.registry import RegistryError, read_yaml

    try:
        rules = RouteRules.model_validate(read_yaml(root, "workflows/routes.yaml"))
        roles = {stage.role for stage in stages.values() if stage.kind == "llm"}
        if set(rules.roles) != roles:
            raise ValueError("invalid_roles")
        if any((role == "developer") != (rule.tier == "risk") for role, rule in rules.roles.items()):
            raise ValueError("invalid_tier")
        return rules
    except ValueError:
        raise RegistryError("invalid_route_rules", "workflows/routes.yaml") from None


def cli_order(rules: RouteRules, role: str) -> tuple[Cli, ...]:
    return rules.roles[role].cli


def tier_for(rules: RouteRules, stage: Any, risk: Literal["low", "med", "high"] | None, repair: bool) -> Tier:
    tier = rules.roles[stage.role].tier
    if tier == "risk":
        # Thiếu risk được coi là high.
        return "strong" if repair or risk is None or risk == "high" else "cheap"
    return tier


def independence(author_cli: Cli, reviewer_cli: Cli) -> Literal["same", "different"]:
    return "same" if author_cli == reviewer_cli else "different"


def review_order(order: tuple[Cli, ...], author_cli: Cli | None) -> tuple[Cli, ...]:
    """Put the other CLI first for the design reviewer while preserving both groups."""
    if author_cli is None:
        return order
    preferred = [cast(Cli, cli) for cli in order if cli != author_cli]
    preferred.extend(cast(Cli, cli) for cli in order if cli == author_cli)
    return cast(tuple[Cli, ...], tuple(preferred))


def rules_for(request_row: Any, current: RouteRules) -> RouteRules:
    if request_row.route_rules is None and request_row.route_rule_version is None:
        return current
    try:
        rules = RouteRules.model_validate(request_row.route_rules)
        if rules.version != request_row.route_rule_version:
            raise ValueError
        return rules
    except ValueError:
        raise ValueError("route_rules_version_mismatch") from None


def pin_rules(conn: Connection, request_row: Any, current: RouteRules) -> RouteRules:
    rules = rules_for(request_row, current)
    if request_row.route_rules is None:
        conn.execute(
            update(request)
            .where(
                request.c.project_id == request_row.project_id,
                request.c.id == request_row.id,
                request.c.route_rules.is_(None),
            )
            .values(route_rule_version=rules.version, route_rules=rules.model_dump(mode="json"))
        )
    return rules
