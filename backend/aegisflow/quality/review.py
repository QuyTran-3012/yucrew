"""Kiểm tra phạm vi và theo dõi nhận xét."""

from hashlib import sha256

from aegisflow.context.globs import matches
from aegisflow.contracts.artifacts import FollowUp, Plan, Review


def check_review(review: Review, plan: Plan) -> tuple[str, ...]:
    tasks = {task.key: task for task in plan.tasks}
    codes: set[str] = set()
    for item in review.must_fix:
        task = tasks.get(item.task_key)
        if task is None:
            codes.add("unknown_task")
        elif not any(matches(item.file, pattern) for pattern in task.allowed_files):
            codes.add("outside_task")
    return tuple(sorted(codes))


def follow_up_key(item: FollowUp) -> str:
    return sha256(" ".join(item.title.split()).casefold().encode("utf-8")).hexdigest()


def follow_ups(review: Review, known: frozenset[str]) -> tuple[FollowUp, ...]:
    seen = set(known)
    result = []
    for item in review.follow_up:
        key = follow_up_key(item)
        if key not in seen:
            result.append(item)
            seen.add(key)
    return tuple(result)
