from itertools import permutations

import pytest

from aegisflow.usage.counters import CounterSample, apply_sample


def sample(event, tokens, mode="cumulative", branch="a", reset=False, call_key="call"):
    return CounterSample.model_validate(
        dict(call_key=call_key, branch=branch, source_event_id=event, mode=mode, tokens=tokens, reset=reset)
    )


def test_cumulative_final_and_review():
    cursor = None
    deltas = []
    for event, value, mode in [
        ("a", 40, "cumulative"),
        ("b", 75, "cumulative"),
        ("c", 75, "cumulative"),
        ("d", 75, "final"),
    ]:
        cursor, delta = apply_sample(cursor, sample(event, value, mode))
        deltas.append(delta.tokens)
    assert sum(deltas) == 75
    updated, delta = apply_sample(cursor, sample("e", 12))
    assert updated == cursor and delta.status == "needs_review" and delta.tokens == 0


def test_delta_duplicate_and_call_identity():
    cursor, first = apply_sample(None, sample("a", 12, "delta"))
    updated, duplicate = apply_sample(cursor, sample("a", 12, "delta"))
    assert first.tokens == 12 and duplicate.tokens == 0 and duplicate.status == "duplicate"
    assert updated == cursor
    with pytest.raises(ValueError):
        apply_sample(cursor, sample("b", 1, call_key="other"))


def test_fork_reset_and_final_correction():
    cursor, _ = apply_sample(None, sample("a", 75))
    unchanged, review = apply_sample(cursor, sample("b", 12, branch="b"))
    assert unchanged == cursor and review.status == "needs_review" and review.tokens == 0
    cursor, delta = apply_sample(cursor, sample("b", 12, branch="b", reset=True))
    assert delta.tokens == 12
    cursor, delta = apply_sample(cursor, sample("c", 100, "final", branch="b"))
    assert delta.tokens == 88
    cursor, delta = apply_sample(cursor, sample("d", 90, "final", branch="b"))
    assert delta.tokens == -10 and delta.correction_of == "c"
    assert cursor.counted == 75 + 90


def test_final_after_a_reset_keeps_what_was_spent_before():
    cursor, _ = apply_sample(None, sample("a", 75))
    cursor, _ = apply_sample(cursor, sample("b", 12, reset=True))
    cursor, delta = apply_sample(cursor, sample("c", 12, "final"))
    assert delta.tokens == 0 and cursor.counted == 87


def test_repeated_deliveries_preserve_total():
    events = [sample("a", 40), sample("b", 75), sample("c", 75, "final")]
    for order in permutations(range(6)):
        sequence = [i % 3 for i in order]
        if [sequence.index(i) for i in range(3)] != sorted(sequence.index(i) for i in range(3)):
            continue
        cursor = None
        total = 0
        for i in sequence:
            cursor, delta = apply_sample(cursor, events[i])
            total += delta.tokens
        assert total == 75
