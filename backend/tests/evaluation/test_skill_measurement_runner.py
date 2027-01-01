from pathlib import Path

import pytest

from aegisflow.evaluation.skill_measurement_runner import (
    SkillMeasurementError,
    skill_schedule,
    validate_request,
)

ROOT = Path(__file__).resolve().parents[3]


def test_skill_schedule_alternates_arms_for_every_group_and_task():
    slots = skill_schedule(ROOT, ("implement-core",), 3)
    assert len(slots) == 12
    assert [(slot.task, slot.arm) for slot in slots[:4]] == [
        ("task-1", "off"),
        ("task-1", "on"),
        ("task-2", "on"),
        ("task-2", "off"),
    ]


@pytest.mark.parametrize(
    "groups,code",
    (
        (("no-such-group",), "unknown_group"),
        (("implement-vue",), "tasks_missing"),
    ),
)
def test_skill_schedule_refuses_unknown_or_taskless_groups(groups, code):
    with pytest.raises(SkillMeasurementError, match=code):
        skill_schedule(ROOT, groups, 3)


def test_only_one_filters_exact_arm_and_task_and_budget_is_checked_before_work():
    slot = validate_request(
        ROOT,
        ("implement-core",),
        runs=3,
        expect_per_run=100,
        max_tokens=100,
        only_one=("on", "task-2"),
    )
    assert [(item.task, item.arm) for item in slot] == [("task-2", "on")]
    with pytest.raises(SkillMeasurementError, match="estimate_exceeds_limit"):
        validate_request(ROOT, ("implement-core",), runs=3, expect_per_run=100, max_tokens=1199)


def test_cut_off_run_is_failed_and_group_validation_requires_selected_skill():
    from aegisflow.evaluation.code_map_trial import Run
    from aegisflow.evaluation.skill_measurement_runner import validate_run

    run = Run(task="task-1", arm="on", round=1, cut_off=True)
    assert run.verify == "failed"
    with pytest.raises(SkillMeasurementError, match="skill_not_selected"):
        validate_run("implement-core", "on", run.model_copy(update={"skills_attached": ()}))
