from uuid import uuid4

import pytest
from sqlalchemy import insert

from aegisflow.db import tables as t
from aegisflow.orchestration.learning import has_something_to_learn
from tests.api.conftest import artifact_row


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        ("failure", True),
        ("quota", False),
        ("auth", False),
        ("moved_base", False),
        ("rejection", True),
        ("design", True),
        ("follow_up", True),
        ("must_fix", True),
        ("null_review", True),
        ("empty_review", False),
    ],
)
def test_learning_history(db, run_seed, owner, history, expected):
    project, request, run = run_seed(run_status="cancelled" if history == "moved_base" else "succeeded")
    attempt = uuid4().hex
    error = {"failure": "test_fail", "quota": "quota", "auth": "auth", "moved_base": "test_fail"}.get(history)
    db.execute(
        insert(t.attempt).values(
            project_id=project,
            request_id=request,
            stage_run_id=run,
            id=attempt,
            generation=1,
            policy_epoch=0,
            error_kind=error,
        )
    )
    if history == "rejection":
        db.execute(
            insert(t.gate).values(
                project_id=project,
                request_id=request,
                gate_run_id=run,
                kind="plan",
                target_revision=1,
                revision=1,
                digest="digest",
                blockers=[],
            )
        )
        db.execute(
            insert(t.approval).values(
                project_id=project,
                request_id=request,
                id=uuid4().hex,
                gate_run_id=run,
                gate="plan",
                target_id=request,
                revision=1,
                digest="digest",
                decision="rejected",
                actor_id=owner,
            )
        )
    if history == "design":
        db.execute(
            insert(t.design_thread).values(
                project_id=project,
                request_id=request,
                id=uuid4().hex,
                target_kind="screen",
                target_id="screen",
                opened_digest="digest",
                body="Comment",
                created_by=owner,
                status="open",
            )
        )
    if history in ("follow_up", "must_fix", "null_review", "empty_review"):
        content = None if history == "null_review" else {"follow_up": [], "must_fix": []}
        if history in ("follow_up", "must_fix"):
            assert content is not None
            content[history] = [{"item": "value"}]
        db.execute(
            insert(t.artifact).values(
                **artifact_row(
                    project,
                    request,
                    run,
                    attempt,
                    "review",
                    id=uuid4().hex,
                    content=content,
                )
            )
        )
    assert has_something_to_learn(db, project, request) is expected
