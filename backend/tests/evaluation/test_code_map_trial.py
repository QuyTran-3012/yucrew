import json

import pytest

from aegisflow.contracts.entities import ErrorKind
from aegisflow.evaluation.code_map_trial import Run, conclusion, render, report, run_schedule, schedule


def sample(slot, tokens=100, **kwargs):
    return Run(
        task=slot.task,
        arm=slot.arm,
        input_tokens=tokens,
        output_tokens=0,
        verify="passed",
        hidden_tests="passed",
        **kwargs,
    )


def test_schedule_alternates_first_arm_per_task_and_rejects_fewer_than_three():
    slots = schedule(3)
    assert len(slots) == 12
    assert [(s.task, s.arm) for s in slots[:4]] == [
        ("task-1", "off"),
        ("task-1", "on"),
        ("task-2", "on"),
        ("task-2", "off"),
    ]
    assert [s.arm for s in slots if s.task == "task-1"] == ["off", "on", "on", "off", "off", "on"]
    with pytest.raises(ValueError, match="too_few_rounds"):
        schedule(2)


def test_budget_refuses_upfront_and_stops_before_next_run():
    slots = schedule(3)
    calls = []

    def execute(slot):
        calls.append(slot)
        return sample(slot, 250)

    with pytest.raises(ValueError, match="estimate_exceeds_limit"):
        run_schedule(slots, expect_per_run=100, max_tokens=1199, execute=execute)
    assert not calls
    runs = run_schedule(slots, expect_per_run=100, max_tokens=1200, execute=execute)
    assert len(runs) == 5
    assert len(calls) == 5


def test_unknown_usage_stops_without_treating_it_as_zero():
    calls = []

    def execute(slot):
        calls.append(slot)
        return Run(task=slot.task, arm=slot.arm)

    assert len(run_schedule(schedule(3), expect_per_run=1, max_tokens=12, execute=execute)) == 1
    assert len(calls) == 1


def test_conclusion_compares_tasks_and_does_not_prove_overlapping_arms():
    slots = schedule(3)
    good = tuple(sample(s, 10 if s.arm == "on" else 100) for s in slots)
    assert conclusion(good, completed=True) == "đạt"
    assert conclusion(good, completed=False) == "chưa chứng minh"
    overlap = tuple(sample(s, 100) for s in slots)
    assert conclusion(overlap, completed=True) == "chưa chứng minh"
    worse = tuple(sample(s, 200 if s.arm == "on" else 100) for s in slots)
    assert conclusion(worse, completed=True) == "không đạt"
    failed = tuple(r.model_copy(update={"hidden_tests": "failed"}) if r.arm == "on" else r for r in good)
    assert conclusion(failed, completed=True) == "không đạt"
    missing = tuple(r.model_copy(update={"input_tokens": None}) if r.arm == "on" else r for r in good)
    assert conclusion(missing, completed=True) == "chưa chứng minh"


def test_render_contains_only_allowlisted_values_and_marks_missing():
    runs = tuple(sample(slot, 10, files_read=2) for slot in schedule(3))
    data, table = render(report("fake-cli", runs, completed=True))
    parsed = json.loads(data)
    assert len(parsed["runs"]) == 12
    assert parsed["runs"][0]["cache_read_tokens"] is None
    assert "Chưa có số liệu" in table
    assert "File đọc" in table
    assert "### task-1" in table and "### task-2" in table
    assert "chưa chứng minh" in table
    with pytest.raises(ValueError):
        report("a/b@example.invalid", runs, completed=True)


def test_quality_is_checked_for_verify_and_hidden_tests_separately():
    runs = []
    for slot in schedule(3):
        run = sample(slot, 10 if slot.arm == "on" else 100)
        if slot.arm == "off" and slot.task == "task-1" and slot.round == 1:
            run = run.model_copy(update={"hidden_tests": "failed"})
        if slot.arm == "on" and slot.task == "task-1" and slot.round == 1:
            run = run.model_copy(update={"verify": "failed"})
        runs.append(run)
    assert conclusion(tuple(runs), completed=True) == "không đạt"


def test_distinct_task_ranges_prove_reduction():
    values = {("task-1", "off"): 100, ("task-1", "on"): 50, ("task-2", "off"): 200, ("task-2", "on"): 150}
    runs = tuple(sample(slot, values[slot.task, slot.arm]) for slot in schedule(3))
    assert conclusion(runs, completed=True) == "đạt"


def test_cut_off_run_is_failed_and_stops_even_with_small_reported_usage():
    calls = []

    def execute(slot):
        calls.append(slot)
        return sample(slot, 1, cut_off=True)

    runs = run_schedule(schedule(3), expect_per_run=100, max_tokens=1200, execute=execute)
    assert len(calls) == 1
    assert runs[0].verify == "failed"
    assert runs[0].tokens is None
    assert runs[0].stop_code == "interrupted"
    assert conclusion(runs, completed=True) == "chưa chứng minh"


def test_executor_timeout_is_a_failed_run_with_unknown_cost():
    def execute(slot):
        raise TimeoutError("untrusted runtime output")

    runs = run_schedule(schedule(3), expect_per_run=100, max_tokens=1200, execute=execute)
    assert len(runs) == 1
    assert runs[0].cut_off and runs[0].verify == "failed"
    assert runs[0].tokens is None
    raw, _ = render(report("fake-cli", runs, completed=False))
    assert "untrusted" not in raw


def test_one_task_with_higher_tokens_disproves_reduction():
    values = {("task-1", "off"): 100, ("task-1", "on"): 110, ("task-2", "off"): 200, ("task-2", "on"): 210}
    runs = tuple(sample(slot, values[slot.task, slot.arm]) for slot in schedule(3))
    assert conclusion(runs, completed=True) == "không đạt"


def test_report_keeps_each_impact_state_separate():
    run = Run(
        task="task-1",
        arm="off",
        impact_fixed=3,
        impact_checked=1,
        impact_broken=0,
        impact_unknown=2,
        impact_not_checked=4,
    )
    raw, table = render(report("fake-cli", (run,), completed=False))
    value = json.loads(raw)["runs"][0]
    assert [value["impact_" + name] for name in ("fixed", "checked", "broken", "unknown", "not_checked")] == [
        3,
        1,
        0,
        2,
        4,
    ]
    assert "Điểm đã sửa" in table and "Điểm chưa kiểm được" in table


def test_missing_usage_is_failed_and_reported_with_progress(capsys):
    def execute(slot):
        return Run(task=slot.task, arm=slot.arm, round=slot.round, errors=(ErrorKind.TIMEOUT,))

    runs = run_schedule(schedule(3), expect_per_run=1, max_tokens=12, execute=execute)
    assert runs[0].verify == "failed" and runs[0].cut_off
    _, table = render(report("fake-cli", runs, completed=False))
    assert "task-1" in table and "timeout" in table and "missing_usage" in table
    assert "0/12" in capsys.readouterr().out


def test_guard_failure_is_visible_and_stops(capsys):
    def execute(slot):
        raise ValueError("measurement_map_prompt_missing")

    runs = run_schedule(schedule(3), expect_per_run=1, max_tokens=12, execute=execute)
    assert runs[0].stop_code == "measurement_map_prompt_missing"
    assert "measurement_map_prompt_missing" in render(report("fake-cli", runs, completed=False))[1]
    assert "0/12" in capsys.readouterr().out
