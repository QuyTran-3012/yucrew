from aegisflow.contracts.artifacts import FollowUp, MustFix, Plan, PlanTask, Review
from aegisflow.quality.review import check_review, follow_up_key, follow_ups


def test_review_scope_and_unchanged():
    task = PlanTask.model_construct(key="TASK-1", depends_on=(), allowed_files=("src/**",))
    plan = Plan.model_construct(tasks=(task,))
    item = MustFix(task_key="TASK-1", file="src/a.py", problem="problem", fix="fix")
    review = Review(verdict="changes", must_fix=(item,), follow_up=())
    assert check_review(review, plan) == ()
    outside = item.model_copy(update={"file": "other/a.py"})
    unknown = item.model_copy(update={"task_key": "TASK-2"})
    review = review.model_copy(update={"must_fix": (outside, unknown, outside)})
    assert check_review(review, plan) == ("outside_task", "unknown_task")
    assert check_review(Review(verdict="approve", must_fix=(), follow_up=()), plan) == ()


def test_follow_ups_normalize_and_deduplicate():
    first = FollowUp(title="  Some   Work ", why="first")
    duplicate = FollowUp(title="some work", why="second")
    other = FollowUp(title="Other", why="third")
    review = Review(verdict="approve", must_fix=(), follow_up=(first, duplicate, other))
    assert follow_up_key(first) == follow_up_key(duplicate)
    assert follow_ups(review, frozenset({follow_up_key(other)})) == (first,)
