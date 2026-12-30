"""Lập ma trận chụp từ plan đã được giữ lại."""

from collections.abc import Collection
from typing import Literal

from aegisflow.contracts.artifacts import ContextPack, Plan
from aegisflow.contracts.base import Contract, Flag, Id
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.ui_config import UiConfig


class DesignBundle(Contract):
    mode: Literal["none", "design", "provided", "base_capture"]
    keys: tuple[Id, ...]
    missing: tuple[Id, ...]
    tokens_present: Flag


def prepare_design(
    plan: Plan,
    pack: ContextPack,
    config: UiConfig | None,
    *,
    workflow: str,
    dropped_tasks: Collection[str],
    provided: frozenset[str],
) -> DesignBundle:
    ui_tasks = tuple(task.ui for task in plan.tasks if task.key not in dropped_tasks and task.ui is not None)
    tokens_present = bool(pack.design_system.tokens)
    if not ui_tasks:
        return DesignBundle(mode="none", keys=(), missing=(), tokens_present=tokens_present)
    if config is None:
        raise DesignRejected("ui_config_missing")

    task_pairs = {(route, state) for ui in ui_tasks for route in ui.routes for state in ui.states}
    unknown = tuple(sorted({state for _, state in task_pairs if state not in config.states}))
    if unknown:
        raise DesignRejected("ui_state_unknown")
    keys = tuple(
        comparison_key(
            route, state, viewport, config.locale, config.theme, fixture_version(config.states[state])
        )
        for route, state in sorted(task_pairs)
        for viewport in config.viewports
    )
    if len(keys) > 64:
        raise DesignRejected("ui_matrix_too_large")
    if workflow == "refactor":
        return DesignBundle(mode="base_capture", keys=keys, missing=(), tokens_present=tokens_present)
    missing = tuple(key for key in keys if key not in provided)
    if not missing:
        return DesignBundle(mode="provided", keys=keys, missing=(), tokens_present=tokens_present)
    return DesignBundle(mode="design", keys=keys, missing=missing, tokens_present=tokens_present)
