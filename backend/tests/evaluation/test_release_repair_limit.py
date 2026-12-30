"""P1-6: hết lượt sửa theo review thì lỗi must-fix vẫn chặn PR trên workflow bugfix."""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from tests.delivery.small_lab import small_lab  # noqa: F401
from tests.workflows.test_bugfix_refactor import configure

MUST_FIX = {"task_key": "TASK-001", "file": "src/list-notes.mjs", "problem": "bug", "fix": "fix it"}


def review_script(lab, *, then_lower):
    """Lượt đầu đòi sửa; từ lượt sau reviewer hoặc giữ must-fix, hoặc đổi verdict cho qua."""
    verdicts = []

    def review(data, work):
        verdict = "approve" if then_lower and verdicts else "changes"
        verdicts.append(verdict)
        return {"verdict": verdict, "must_fix": [MUST_FIX], "follow_up": []}

    lab.script["review"] = review
    return verdicts


def configured(lab, *, then_lower):
    configure(lab, workflow="bugfix")
    handoff = lab.script["handoff"]
    runs = []

    def repair(data, work):
        result = handoff(data, work)
        runs.append(1)
        # Lượt sửa phải đổi thật, không thì engine dừng vì no_change chứ không vì hết lượt.
        path = work / "src/list-notes.mjs"
        path.write_text(path.read_text() + f"// repair {len(runs)}\n")
        return result

    lab.script["handoff"] = repair
    return review_script(lab, then_lower=then_lower)


def check_nothing_delivered(lab, row):
    assert row.status != "pr_open"
    assert not lab.pushes and not lab.github.pulls
    with lab.engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.artifact)
                .where(t.artifact.c.request_id == row.id, t.artifact.c.kind == "evidence")
            )
            == 0
        )


@pytest.mark.parametrize("manager_enabled", (False, True))
def test_must_fix_after_the_last_repair_ends_the_request(small_lab, request, manager_enabled):  # noqa: F811
    if not manager_enabled:
        request.getfixturevalue("manager_fix_off")
    lab = small_lab
    verdicts = configured(lab, then_lower=False)
    row = lab.run(workflow="bugfix")
    check_nothing_delivered(lab, row)
    assert verdicts == ["changes", "changes"]
    if manager_enabled:
        assert (row.status, row.blocked_reason) == ("blocked", "manager_fixing")
        with lab.engine.connect() as conn:
            case = conn.execute(select(t.manager_case).where(t.manager_case.c.request_id == row.id)).one()
            assert (case.blocked_reason, case.original_status) == ("retry_limit", "failed")
    else:
        assert (row.status, row.blocked_reason) == ("failed", "retry_limit")
    # Chạy tiếp không phát lượt review mới nào để hạ mức.
    lab.script["review"] = lambda data, work: {"verdict": "approve", "must_fix": [], "follow_up": []}
    row = lab.resume(row)
    assert row.status == ("blocked" if manager_enabled else "failed")
    check_nothing_delivered(lab, row)


def test_approving_over_an_open_must_fix_opens_nothing(small_lab):  # noqa: F811
    lab = small_lab
    verdicts = configured(lab, then_lower=True)
    row = lab.run(workflow="bugfix")
    check_nothing_delivered(lab, row)
    assert verdicts[:2] == ["changes", "approve"]


def test_owner_retry_with_the_must_fix_still_open_opens_nothing(small_lab):  # noqa: F811
    lab = small_lab
    verdicts = configured(lab, then_lower=False)
    row = lab.run(workflow="bugfix")
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{row.id}/retry",
        json={"revision": row.revision},
        headers=lab.signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(row.id, row.revision)},
    )
    assert response.status_code == 200
    row = lab.resume(row)
    assert len(verdicts) > 2 and set(verdicts) == {"changes"}
    check_nothing_delivered(lab, row)
