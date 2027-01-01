from types import SimpleNamespace
from typing import Literal

from aegisflow.evaluation.code_map_trial import Run, conclusion, distribution


def summarize(runs):
    # Hai task dùng cùng mẫu để giữ các kiểm hồi quy của bộ tổng hợp cũ.
    expanded = tuple(run.model_copy(update={"task": task}) for task in ("task-1", "task-2") for run in runs)

    def spread(arm):
        selected = tuple(run for run in runs if run.arm == arm)
        return distribution(tuple(run.tokens for run in selected)) if selected else None

    return SimpleNamespace(
        off=spread("off"), on=spread("on"), conclusion=conclusion(expanded, completed=True)
    )


def sample(arm: Literal["off", "on"], tokens: int, passed: bool = True) -> Run:
    return Run(
        task="task-1",
        arm=arm,
        input_tokens=tokens,
        output_tokens=0,
        verify="passed" if passed else "failed",
        hidden_tests="passed" if passed else "failed",
    )


def test_nonoverlapping_token_ranges_and_quality_support_rule():
    result = summarize(
        tuple(sample("off", n) for n in (100, 110, 120)) + tuple(sample("on", n) for n in (50, 60, 70))
    )
    assert result.off is not None and result.on is not None
    assert result.off.median == 110
    assert (result.on.minimum, result.on.maximum) == (50, 70)
    assert result.conclusion == "đạt"


def test_overlap_or_worse_quality_does_not_prove_rule():
    overlapping = tuple(sample("off", n) for n in (100, 110, 120)) + tuple(
        sample("on", n) for n in (90, 100, 110)
    )
    assert summarize(overlapping).conclusion == "chưa chứng minh"
    worse = tuple(sample("off", n) for n in (100, 110, 120)) + (
        sample("on", 50, False),
        sample("on", 60),
        sample("on", 70),
    )
    assert summarize(worse).conclusion == "không đạt"


def test_too_few_runs_does_not_prove_rule():
    assert summarize((sample("off", 100), sample("on", 10))).conclusion == "chưa chứng minh"


def test_failed_runs_in_both_arms_do_not_prove_quality():
    runs = tuple(sample("off", n, False) for n in (100, 110, 120)) + tuple(
        sample("on", n, False) for n in (50, 60, 70)
    )
    assert summarize(runs).conclusion == "chưa chứng minh"
