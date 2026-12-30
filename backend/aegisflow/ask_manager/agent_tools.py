"""Cấu hình agent chỉ đọc cho Ask Manager."""

import difflib
import json
from datetime import UTC, datetime

from sqlalchemy import Connection, select

from aegisflow.api.agent_registry import _settings
from aegisflow.api.errors import ApiError
from aegisflow.ask_manager.access import Scope, require_owner
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, Cell, ToolResult
from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import Bundle, LoadedVersion
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t


class AgentConfigArgs(Contract):
    stage: str | None = None
    version: str | None = None
    compare_to: str | None = None


def _mask(value: str) -> str:
    return mask_secrets(value.encode()).decode("utf-8", "replace")


def _cut(value: str) -> str:
    return value[:6000] + " [cut]" if len(value) > 6000 else value


def _values(loaded: LoadedVersion, stage: str) -> dict[str, Cell]:
    s = _settings(loaded, stage)
    return {
        "model_level": s.modelTier,
        "cli_order": ", ".join(s.cliOrder),
        "token_limit": s.tokenLimit,
        "minutes": s.minutes,
        "skills": json.dumps(sorted(x.id for x in s.skills if x.enabled)),
    }


def agent_config(
    conn: Connection,
    scope: Scope,
    args: AgentConfigArgs,
    installed_version: Bundle,
    now: datetime | None = None,
) -> ToolResult:
    require_owner(scope)
    version = args.version if args.version is not None else av.effective(conn, installed_version)
    versions = (
        (version,) if args.compare_to is None or args.compare_to == version else (version, args.compare_to)
    )
    loaded = {}
    for item in versions:
        if "\x00" in item:
            raise ApiError(404, "not_found", "Not found")
        try:
            loaded[item] = av.load(conn, item)
        except av.AgentVersionError as error:
            status = 404 if error.code == "snapshot_missing" and item != installed_version.version else 409
            raise ApiError(status, error.code, "Agent snapshot is unavailable") from None
    current = loaded[version]
    old = loaded[args.compare_to] if args.compare_to is not None else None
    keys = sorted(key for key, stage in current.registry.stages.items() if stage.kind == "llm")
    if args.stage is not None:
        if args.stage not in keys or (old is not None and args.stage not in old.config.prompts):
            raise ApiError(404, "not_found", "Not found")
        keys = [args.stage]
    rows: list[tuple[Cell, ...]] = []
    text_value = None
    if old is None and args.stage is None:
        for key in keys:
            s = _settings(current, key)
            rows.append(
                (
                    key,
                    current.registry.stages[key].role,
                    s.modelTier,
                    ", ".join(s.cliOrder),
                    s.tokenLimit,
                    s.minutes,
                    sum(x.enabled for x in s.skills),
                )
            )
        history = conn.execute(
            select(t.evaluation_version.c.created_at, t.evaluation_version.c.action)
            .where(t.evaluation_version.c.subject_version == version)
            .order_by(t.evaluation_version.c.revision.desc())
            .limit(1)
        ).first()
        snapshot_at = conn.scalar(
            select(t.agent_snapshot.c.created_at).where(t.agent_snapshot.c.version == version)
        )
        when = history.created_at if history else snapshot_at
        action = history.action if history else "installed"
        text_value = f"Version {version}; since {when.isoformat() if when else 'unknown'}; action {action}."
        columns = ("stage", "role", "model_level", "cli_order", "token_limit", "minutes", "skills_in_use")
    elif old is None:
        rows = list(_values(current, keys[0]).items())
        text_value = _cut(_mask(_settings(current, keys[0]).prompt))
        columns = ("setting", "value")
    else:
        if args.stage is None:
            keys = sorted(
                set(keys) | {key for key, stage in old.registry.stages.items() if stage.kind == "llm"}
            )
        for key in keys:
            before = _values(old, key) if key in old.config.prompts else {}
            after = _values(current, key) if key in current.config.prompts else {}
            for name in sorted(set(before) | set(after)):
                a, b = before.get(name), after.get(name)
                if a != b:
                    if name == "skills":
                        a_set, b_set = set(json.loads(str(a or "[]"))), set(json.loads(str(b or "[]")))
                        a, b = json.dumps(sorted(a_set - b_set)), json.dumps(sorted(b_set - a_set))
                    rows.append((key, name, a, b))
            a_prompt = _settings(old, key).prompt if key in old.config.prompts else ""
            b_prompt = _settings(current, key).prompt if key in current.config.prompts else ""
            if a_prompt != b_prompt:
                rows.append((key, "prompt", "changed", "changed"))
                if args.stage is not None:
                    lines = list(
                        difflib.unified_diff(
                            _mask(a_prompt).splitlines(), _mask(b_prompt).splitlines(), lineterm=""
                        )
                    )[2:]
                    cut = len(lines) > 80
                    text_value = "\n".join(lines[:80])
                    if cut:
                        text_value += "\n[cut]"
                    text_value = _cut(text_value)
        columns = ("stage", "setting", "old", "new")
    return ToolResult(
        name="agent_config",
        columns=columns,
        rows=tuple(rows[:MAX_ROWS]),
        text=text_value,
        more=len(rows) > MAX_ROWS,
        sources=tuple(Source(kind="agent_version", project_id=None, source_id=x) for x in versions),
        as_of=now or datetime.now(UTC),
    )
