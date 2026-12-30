import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import (
    access,
    agent_tools,
    audit_tools,
    figure_tools,
    health_tools,
    library,
    request_tools,
    run_tools,
    system_tools,
)
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.library import Piece
from aegisflow.ask_manager.tool_types import ToolResult
from aegisflow.contracts.base import Contract

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Context:
    scope: Scope
    registry: Any
    state: Any
    timezone: str
    data_dir: Path
    installed_version: Any


@dataclass(frozen=True)
class Outcome:
    result: ToolResult | None = None
    pieces: tuple[Piece, ...] = ()
    refused: str | None = None


class EmptyArgs(Contract):
    pass


class LibraryArgs(Contract):
    text: Annotated[str, Field(max_length=500)]


@dataclass(frozen=True)
class Entry:
    name: str
    description: str
    args: type[Contract]
    owner: bool
    call: Callable[..., Any]


ENTRIES = (
    Entry(
        "system_status",
        "Is the system working now: worker, sandbox, accounts, budget, approvals, workflow "
        "and other groups, each with its state and reason.",
        EmptyArgs,
        False,
        lambda c, x, a, n: health_tools.system_status(c, x.scope, x.state, n),
    ),
    Entry(
        "list_requests",
        "What is running, waiting or finished: requests with their status; set "
        "waiting_for_owner for those that need a person.",
        request_tools.ListRequestsArgs,
        False,
        lambda c, x, a, n: request_tools.list_requests(c, x.scope, a, n),
    ),
    Entry(
        "get_request",
        "Where one request stands and what it waits for; key looks like REQ-12.",
        request_tools.GetRequestArgs,
        False,
        lambda c, x, a, n: request_tools.get_request(c, x.scope, a, x.registry, n),
    ),
    Entry(
        "list_failures",
        "Which runs failed in the last days (1 to 30), with the error code; can be limited to "
        "one agent role.",
        run_tools.ListFailuresArgs,
        False,
        lambda c, x, a, n: run_tools.list_failures(c, x.scope, a, x.registry, n),
    ),
    Entry(
        "get_run",
        "Why one run of a request failed or how it went; set log to true only when the end of "
        "its log is needed.",
        run_tools.GetRunArgs,
        False,
        lambda c, x, a, n: run_tools.get_run(c, x.scope, a, n, x.data_dir),
    ),
    Entry(
        "list_decisions",
        "What the Manager decided by itself in the last days, for example a retry or a pause, and why.",
        request_tools.ListDecisionsArgs,
        False,
        lambda c, x, a, n: request_tools.list_decisions(c, x.scope, a, n),
    ),
    Entry(
        "search_audit",
        "Who did what and when: approvals, changes of settings and other recorded actions.",
        audit_tools.SearchAuditArgs,
        False,
        lambda c, x, a, n: audit_tools.search_audit(c, x.scope, a, n),
    ),
    Entry(
        "fleet_stats",
        "How well each agent role works: samples, passed runs and the trend.",
        figure_tools.FleetStatsArgs,
        False,
        lambda c, x, a, n: figure_tools.fleet_stats(c, x.scope, a, x.registry, n),
    ),
    Entry(
        "cost_summary",
        "Tokens used in the last days, by day, project, stage or model, against the limit.",
        figure_tools.CostSummaryArgs,
        False,
        lambda c, x, a, n: figure_tools.cost_summary(c, x.scope, a, x.timezone, n),
    ),
    Entry(
        "accounts_status",
        "State of the connected accounts and when a used-up quota returns.",
        EmptyArgs,
        True,
        lambda c, x, a, n: figure_tools.accounts_status(c, x.scope, n),
    ),
    Entry(
        "agent_config",
        "Settings and prompt of the agents; give stage for one agent, compare_to to see what "
        "changed between two versions.",
        agent_tools.AgentConfigArgs,
        True,
        lambda c, x, a, n: agent_tools.agent_config(c, x.scope, a, x.installed_version, n),
    ),
    Entry(
        "evaluations",
        "Which of two agent versions did better on the same test cases.",
        system_tools.EvaluationsArgs,
        True,
        lambda c, x, a, n: system_tools.evaluations(c, x.scope, a, n),
    ),
    Entry(
        "search_library",
        "How YuCrew works, what a word or an error code means, and past incidents and "
        "decisions, found by their words.",
        LibraryArgs,
        False,
        lambda c, x, a, n: library.find(c, x.scope, a.text),
    ),
)


def _schema(model: type[Contract]) -> dict[str, Any]:
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})

    def clean(value: Any) -> Any:
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            if "$ref" in value:
                return clean(definitions[value["$ref"].split("/")[-1]])
            return {k: clean(v) for k, v in value.items() if k not in ("title", "$defs", "default")}
        return value

    return clean(schema)


def described(scope: Scope) -> tuple[dict[str, Any], ...]:
    return tuple(
        {"name": e.name, "description": e.description, "parameters": _schema(e.args)}
        for e in ENTRIES
        if scope.is_owner or not e.owner
    )


def _nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_nul(k) or _nul(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_nul(v) for v in value)
    return False


def run(engine: Engine, context: Context, name: str, args: object, now: datetime | None = None) -> Outcome:
    entry = next((e for e in ENTRIES if e.name == name), None)
    if entry is None:
        return Outcome(refused="unknown_tool")
    try:
        if (
            not isinstance(args, dict)
            or _nul(args)
            or len(json.dumps(args, ensure_ascii=True).encode()) > 4096
        ):
            return Outcome(refused="invalid_args")
        parsed = entry.args.model_validate(args, strict=True)
    except (ValidationError, TypeError, ValueError, RecursionError):
        return Outcome(refused="invalid_args")
    try:
        with engine.begin() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            scope = access.resolve(conn, context.scope.actor_id, context.scope.project_id)
            if entry.owner and not scope.is_owner:
                return Outcome(refused="not_found")
            project = getattr(parsed, "project_id", None)
            if project is not None and project not in scope.project_ids:
                return Outcome(refused="not_found")
            current = Context(
                scope,
                context.registry,
                context.state,
                context.timezone,
                context.data_dir,
                context.installed_version,
            )
            value = entry.call(conn, current, parsed, now)
            if isinstance(value, library.Result):
                return Outcome(pieces=value.pieces)
            return Outcome(result=value)
    except ApiError as error:
        return Outcome(refused="not_found" if error.status == 404 else "unavailable")
    except SQLAlchemyError as error:
        log.warning("ask_tool %s %s", name, type(error).__name__)
        return Outcome(refused="database_error")
    except Exception as error:  # một hàm hỏng không được làm hỏng cả câu hỏi
        log.error("ask_tool %s %s", name, type(error).__name__)
        return Outcome(refused="unavailable")
