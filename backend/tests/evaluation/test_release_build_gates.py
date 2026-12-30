"""P0-4: build hỏng hoặc UI đổi sau review không được mở hay merge PR."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.git import run_git
from tests.api.conftest import artifact_row
from tests.delivery.small_lab import small_lab  # noqa: F401
from tests.delivery.test_base_follow import decide, gate
from tests.delivery.test_merge import trees  # noqa: F401
from tests.orchestration.base_fixtures import commit
from tests.orchestration.test_merge_cycle import case, request_row  # noqa: F401
from tests.orchestration.test_routed_adapter import HANDOFF, PLAN
from tests.workflows.test_to_merge import merge, setup_lab, watch

PREVIEW = "src/list-notes.mjs"


def build_breaks_without_preview(lab):
    """Bước build cuối đỏ khi file mà preview cần không còn ở head đang kiểm."""
    original = lab.verify

    def verify(**kw):
        outcome = original(**kw)
        if kw["source"] is None:
            names = lab.git(lab.clone, "ls-tree", "-r", "--name-only", kw["candidate"].head_sha)
            if PREVIEW not in names.splitlines():
                report = json.loads(outcome.outputs["verify.json"])
                report["passed"] = False
                report["commands"][0]["exit_code"] = 1
                report["suites"][0].update(passed=0, failed=1)
                return type(outcome)(
                    outputs={"verify.json": json.dumps(report).encode()},
                    head_sha=outcome.head_sha,
                    error_kind=None,
                    detail=None,
                )
        return outcome

    lab.adapter.system_stages.verify = verify


def one_task(lab, *, delete):
    """Một task được phép đụng file preview; `delete` quyết định lượt sửa có xóa nó không."""
    task = dict(PLAN["tasks"][0], key="TASK-001", allowed_files=[PREVIEW])
    lab.script["plan"] = lambda data, work: dict(tasks=[task], required_suites=["node-test"])

    def handoff(data, work):
        path = work / PREVIEW
        if delete():
            path.unlink(missing_ok=True)
        else:
            path.write_text(path.read_text().replace("25", "50"))
        return HANDOFF

    lab.script["handoff"] = handoff


def pr_rows(lab, request, table, **where):
    with lab.engine.connect() as conn:
        query = select(table).where(table.c.request_id == request.id)
        return conn.execute(query.where(*(table.c[k] == v for k, v in where.items()))).all()


def test_deleted_preview_file_opens_no_pull_request(small_lab, app):  # noqa: F811
    lab = setup_lab(small_lab, app)
    build_breaks_without_preview(lab)
    one_task(lab, delete=lambda: True)
    row = lab.run()
    finals = pr_rows(lab, row, t.artifact, kind="verify", scope="request")
    assert finals and all(item.content["passed"] is False for item in finals)
    # Build đỏ dừng ngay ở bước verify cuối: security và review không chạy trên head hỏng.
    assert not any(kind == "security" for kind, _ in lab.checks)
    assert row.status != "pr_open"
    assert not pr_rows(lab, row, t.artifact, kind="evidence")
    assert not pr_rows(lab, row, t.gate, kind="pr")
    assert not lab.pushes and not lab.github.pulls and not lab.github.merges


def test_deleted_preview_file_in_a_revision_never_updates_or_merges(small_lab, app):  # noqa: F811
    lab = setup_lab(small_lab, app)
    build_breaks_without_preview(lab)
    feedback = []
    one_task(lab, delete=lambda: bool(feedback))
    request = lab.run()
    assert watch(lab)()
    old = gate(lab, request, "pr")
    pushes, head = len(lab.pushes), lab.github.head()
    feedback.append(True)
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request.id}/approvals",
        json={
            "gateRunId": old.gate_run_id,
            "gate": old.kind,
            "revision": old.revision,
            "digest": old.digest,
            "decision": "request_changes",
            "comment": "Remove the preview file",
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(old.gate_run_id, old.revision)},
    )
    assert response.status_code == 200
    row = lab.resume(request)
    assert row.status != "pr_open"
    assert (len(lab.pushes), lab.github.head(), lab.github.creates) == (pushes, head, 1)
    assert any(
        item.content["passed"] is False
        for item in pr_rows(lab, row, t.artifact, kind="verify", scope="request")
    )
    calls = squash_calls(lab)
    assert decide(lab, request, old).status_code != 200
    merge(lab)()
    assert calls == [] and lab.github.merges == []


def squash_calls(lab):
    """Đếm mọi lần gọi squash: GitHub giả tự từ chối head lạ nên `merges` không đủ."""
    calls, original = [], lab.github.squash

    def squash(*args, **kwargs):
        calls.append(kwargs["head_sha"])
        return original(*args, **kwargs)

    lab.github.squash = squash
    return calls


def delete_on_branch(lab, head):
    """Ai đó đẩy lên nhánh PR một commit xóa file preview."""
    new = commit(lab.remote, head, {PREVIEW: None})
    run_git(lab.remote, "update-ref", "refs/heads/" + lab.github.intent.branch, new)


def change_ui_on_branch(lab, head):
    new = commit(lab.remote, head, {"src/view.jsx": "export const View = () => <main />;\n"})
    run_git(lab.remote, "update-ref", "refs/heads/" + lab.github.intent.branch, new)


@pytest.mark.parametrize("change", (delete_on_branch, change_ui_on_branch))
def test_approval_never_merges_a_head_changed_afterwards(small_lab, app, change):  # noqa: F811
    lab = setup_lab(small_lab, app)
    request = lab.run()
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    change(lab, lab.github.head())
    calls = squash_calls(lab)
    merge(lab)()
    assert calls == [] and lab.github.merges == []
    with lab.engine.connect() as conn:
        status = conn.scalar(select(t.request.c.status).where(t.request.c.id == request.id))
    assert status != "merged"


def test_ui_commit_after_review_opens_no_pull_request(small_lab, monkeypatch):  # noqa: F811
    lab = small_lab
    original = lab.adapter.system_stages.open_pr
    reached = []

    def change(engine, **kwargs):
        data = kwargs["stage_input"]
        if not reached:
            new = commit(lab.clone, data.head_sha, {"src/view.jsx": "export const View = 1;\n"})
            with engine.begin() as conn:
                conn.execute(update(t.request).where(t.request.c.id == data.request_id).values(head_sha=new))
            reached.append(True)
        return original(engine, **kwargs)

    monkeypatch.setattr(lab.adapter.system_stages, "open_pr", change)
    row = lab.run()
    assert reached and row.status != "pr_open"
    assert not lab.pushes and not lab.github.pulls
    view = lab.client.get(f"/api/v1/projects/{lab.project}/requests/{row.id}/delivery").json()
    assert view["reason"] == "stale_revision"


@pytest.mark.parametrize("ui_changed", (False, True))
def test_ui_checked_again_after_review_is_not_merged(engine, case, ui_changed):  # noqa: F811
    """Cổng PR đã duyệt; một lượt QA mới của UI làm bằng chứng đã khóa thành cũ."""
    c = case
    with engine.begin() as conn:
        verify = conn.execute(select(t.artifact).where(t.artifact.c.kind == "verify")).one()

        def browser_qa(**over):
            values = artifact_row(
                c.p,
                c.r,
                verify.stage_run_id,
                verify.attempt_id,
                "browser_qa",
                head_sha=c.trees.head,
                base_sha=verify.base_sha,
                content={"passed": True},
            )
            conn.execute(insert(t.artifact).values(**(values | over)))
            return values["id"]

        sealed = browser_qa()
        evidence = conn.execute(select(t.artifact).where(t.artifact.c.kind == "evidence")).one()
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == evidence.id)
            .values(content=dict(evidence.content) | {"browser_qa_id": sealed})
        )
        conn.execute(update(t.request).values(touches_ui=True))
        if ui_changed:
            browser_qa(created_at=datetime.now(UTC))
    c.worker()
    assert len(c.calls) == (0 if ui_changed else 1)
    assert (request_row(engine, c).status == "merged") is not ui_changed
