from datetime import UTC, datetime

import pytest

from aegisflow.contracts.artifacts import ContextPack, DesignSystem, Plan, PlanTask, Stack, TaskUi
from aegisflow.design.bundle import prepare_design
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget

SHA = "a" * 64
GIT = "b" * 40


def make_config(*states: str) -> UiConfig:
    return UiConfig(
        build=("npm", "run", "build"),
        start=("npm", "run", "start"),
        port=3000,
        ready_path="/health",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2026, 12, 24, tzinfo=UTC),
        states={name: UiState(ready=UiTarget(label="App"), query={}, env={}, network=()) for name in states},
    )


def make_plan(routes: tuple[str, ...] = ("/",), states: tuple[str, ...] = ("ready",), *, ui=True) -> Plan:
    task = PlanTask(
        key="TASK-1",
        title="UI",
        goal="goal",
        allowed_files=("web/app.tsx",),
        depends_on=(),
        tests=("test",),
        criteria=("AC-1",),
        touches_ui=ui,
        touches_backend=False,
        risk="low",
        ui=TaskUi(routes=routes, states=states, new_components=(), preview_files=()) if ui else None,
        skills=(),
    )
    return Plan(
        version=1,
        digest=SHA,
        base_sha=GIT,
        workflow="ui-feature",
        acceptance_digest=SHA,
        config_digest=SHA,
        tasks=(task,),
        required_suites=(),
        missing_skills=(),
    )


def make_pack(*, tokens: bool) -> ContextPack:
    return ContextPack(
        base_sha=GIT,
        summary="summary",
        tree=(),
        symbols={},
        commands={},
        rule_sources=(),
        size_bytes=0,
        config_digest=SHA,
        extractor_version="v1",
        design_system=DesignSystem(
            token_sources=(), tokens={"color": "red"} if tokens else {}, components=(), preview_mode="route"
        ),
        stack=Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=()),
    )


def test_prepare_design_uses_surviving_tasks_in_stable_order() -> None:
    plan = make_plan(routes=("/b", "/a"), states=("ready",))
    bundle = prepare_design(
        plan,
        make_pack(tokens=False),
        make_config("ready"),
        workflow="ui-feature",
        dropped_tasks=frozenset(),
        provided=frozenset(),
    )
    reversed_plan = make_plan(routes=("/a", "/b"), states=("ready",))
    reversed_bundle = prepare_design(
        reversed_plan,
        make_pack(tokens=False),
        make_config("ready"),
        workflow="ui-feature",
        dropped_tasks=frozenset(),
        provided=frozenset(),
    )

    assert bundle.mode == "design"
    assert bundle.keys == reversed_bundle.keys
    assert bundle.missing == bundle.keys
    assert bundle.tokens_present is False


def test_prepare_design_refactor_and_provided_modes() -> None:
    plan = make_plan()
    pack = make_pack(tokens=True)
    config = make_config("ready")
    base = prepare_design(
        plan, pack, config, workflow="refactor", dropped_tasks=frozenset(), provided=frozenset()
    )
    provided = prepare_design(
        plan, pack, config, workflow="ui-feature", dropped_tasks=frozenset(), provided=frozenset(base.keys)
    )

    assert base.mode == "base_capture"
    assert provided.mode == "provided"
    assert provided.tokens_present is True


def test_prepare_design_rejects_unknown_state_and_oversized_matrix() -> None:
    with pytest.raises(DesignRejected, match="ui_state_unknown"):
        prepare_design(
            make_plan(states=("missing",)),
            make_pack(tokens=False),
            make_config("ready"),
            workflow="ui-feature",
            dropped_tasks=frozenset(),
            provided=frozenset(),
        )

    many_routes = tuple(f"/{index}" for index in range(33))
    with pytest.raises(DesignRejected, match="ui_matrix_too_large"):
        prepare_design(
            make_plan(routes=many_routes, states=("ready", "other")),
            make_pack(tokens=False),
            make_config("ready", "other"),
            workflow="ui-feature",
            dropped_tasks=frozenset(),
            provided=frozenset(),
        )


def test_prepare_design_drops_a_task_route_and_requires_config_for_ui() -> None:
    plan = make_plan(routes=("/kept",))
    second = make_plan(routes=("/dropped",))
    combined = plan.model_copy(
        update={"tasks": (plan.tasks[0], second.tasks[0].model_copy(update={"key": "TASK-2"}))}
    )
    bundle = prepare_design(
        combined,
        make_pack(tokens=False),
        make_config("ready"),
        workflow="ui-feature",
        dropped_tasks=frozenset({"TASK-2"}),
        provided=frozenset(),
    )

    assert all("%2Fdropped" not in key for key in bundle.keys)
    with pytest.raises(DesignRejected, match="ui_config_missing"):
        prepare_design(
            plan,
            make_pack(tokens=False),
            None,
            workflow="ui-feature",
            dropped_tasks=frozenset(),
            provided=frozenset(),
        )


def test_prepare_design_without_ui_is_none_even_without_config() -> None:
    bundle = prepare_design(
        make_plan(ui=False),
        make_pack(tokens=False),
        None,
        workflow="ui-feature",
        dropped_tasks=frozenset(),
        provided=frozenset(),
    )

    assert bundle.mode == "none"


def test_prepare_design_does_not_mix_routes_and_states_between_tasks() -> None:
    first = make_plan(routes=("/first",), states=("ready",)).tasks[0]
    second = make_plan(routes=("/second",), states=("empty",)).tasks[0].model_copy(update={"key": "TASK-2"})
    plan = make_plan().model_copy(update={"tasks": (first, second)})
    bundle = prepare_design(
        plan,
        make_pack(tokens=False),
        make_config("ready", "empty"),
        workflow="ui-feature",
        dropped_tasks=frozenset(),
        provided=frozenset(),
    )

    assert len(bundle.keys) == 4
    assert all(not ("%2Ffirst" in key and "empty" in key) for key in bundle.keys)
    assert all(not ("%2Fsecond" in key and "ready" in key) for key in bundle.keys)
