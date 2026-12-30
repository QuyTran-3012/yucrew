"""Kiểm cấu hình nháp ngoài giao dịch giữ khóa."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import ValidationError

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.agent_bundle import AgentVersionError, Bundle, materialize
from aegisflow.context.agent_changes import Changes, apply_changes
from aegisflow.contracts.library import LibraryBinding, LibraryScope
from aegisflow.execution.claude_build import CERTIFIED
from aegisflow.library import loader, resolver
from aegisflow.library.registry import LibraryCandidate
from aegisflow.skills_import.unpack import SourceFile


def check(
    bundle: Bundle,
    stage_id: str,
    data: dict[str, Any],
    current: bool,
    library: LibraryCandidate | None = None,
    added: Mapping[str, tuple[SourceFile, ...]] | None = None,
    added_error: str | None = None,
    library_error: Literal["missing", "library_revoked", "unknown_stack", "cases_not_proven", "invalid"]
    | None = None,
):
    base = materialize(bundle)
    stage = base.registry.stages[stage_id]
    assert stage.budget is not None
    result: list[dict[str, Any]] = []

    def add(code: str, passed: bool, **numbers: Any) -> None:
        result.append({"code": code, "passed": passed, **numbers})

    prompt = data.get("prompts", {}).get(stage_id, base.config.prompts[stage_id])
    add("prompt_length", 1 <= len(prompt) <= 6000, value=len(prompt), limit=6000)
    # `diff` và `patch` lấy từ bản làm việc, agent không tự ghi file đó.
    names = [o.name for o in stage.all_outputs if o.owner == "llm" and o.name not in ("diff", "patch")]
    add("prompt_outputs", all(name in prompt for name in names))
    add("prompt_secret", not bool(find_secrets(prompt.encode("utf-8"))))
    limits = []
    for workflow in base.registry.workflows.values():
        members = (
            *workflow.planning,
            *workflow.after_plan,
            *workflow.design.stages,
            *workflow.per_task,
            *workflow.final.stages,
        )
        if stage_id in members and workflow.budget and workflow.budget.max_tokens is not None:
            limits.append(workflow.budget.max_tokens)
    token = data.get("token_limit", {}).get(stage_id, stage.budget.max_tokens)
    limit = min(limits) if limits else None
    add(
        "token_limit",
        token is not None and token >= 1000 and (limit is None or token <= limit),
        value=token,
        limit=limit,
    )
    minutes = data.get("minutes", {}).get(stage_id, stage.budget.max_minutes)
    add("minutes", 1 <= minutes <= 180, value=minutes, limit=180)
    known = {s.id for s in base.config.skills if s.available}
    skills = data.get("skills", {}).get(stage_id, ())
    add("skills_available", len(set(skills)) == len(skills) and all(s in known for s in skills))
    order = data.get("cli_order", {}).get(stage.role)
    targets = [s for s in base.registry.stages.values() if s.kind == "llm" and s.role == stage.role]
    add(
        "cli_supported",
        order is None
        or (
            bool(order)
            and len(set(order)) == len(order)
            and all(
                (cli, "edit" if s.write_mode == "isolated_copy" else "read") in CERTIFIED
                for s in targets
                for cli in order
            )
        ),
    )
    add("base_current", current)
    if data.get("library"):
        code = library_error or ("missing" if library is None else None)
        add("library_available", code is None, **({"errorCode": code} if code else {}))
        if library is not None and code is None:
            try:
                content = loader.parse(library.files, library.policy.library_digest)
                stacks = {item.metadata.id: item.metadata for item in content.stacks}
                failure = None
                for stage_policy in library.policy.stages:
                    for stack in content.stacks:
                        versions: dict[str, str] = {}
                        seen: set[str] = set()

                        pending = [stack.metadata.id]
                        while pending:
                            key = pending.pop()
                            if key in seen:
                                continue
                            seen.add(key)
                            versions.update(stacks[key].supports)
                            pending.extend(stacks[key].requires)
                        binding = LibraryBinding(
                            scopes=(LibraryScope(path=".", stack_id=stack.metadata.id, versions=versions),),
                            revision=1,
                            confirmed_by="check",
                            confirmed_at=datetime(2000, 1, 1, tzinfo=UTC),
                        )
                        try:
                            resolver.resolve(
                                content,
                                library.policy.library_digest,
                                binding,
                                library.policy,
                                stage_policy.stage_id,
                                (),
                            )
                        except resolver.ResolutionError as exc:
                            if exc.code != "budget":
                                raise
                            failure = {
                                "stage": stage_policy.stage_id,
                                "part": exc.ids[0],
                                "value": exc.numbers[0],
                                "limit": exc.numbers[1],
                            }
                            break
                    if failure:
                        break
                add("library_budget", failure is None, **(failure or {}))
            except (ValueError, KeyError):
                add("library_budget", False, errorCode="invalid")
    built = None
    error = None
    try:
        if added_error is not None:
            raise AgentVersionError(added_error)
        built = apply_changes(
            bundle, Changes.model_validate(data), library if library_error is None else None, added=added
        )
    except AgentVersionError as exc:
        error = exc.code
    except (ValidationError, ValueError, UnicodeError, OSError):
        error = "snapshot_invalid"
    add("builds", error is None, **({"errorCode": error} if error else {}))
    add("has_changes", built is None or built.version != bundle.version)
    return result, built
