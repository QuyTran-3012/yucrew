"""Bước cuối chạy thật qua worker: bài học thành bản nháp, không có thao tác ngoài nào."""

from sqlalchemy import func, select

from aegisflow.db import tables as t
from tests.workflows.test_to_merge import decide, gate, merge, setup_lab, watch

pytest_plugins = ("tests.delivery.small_lab",)


def test_learn_stage_turns_lessons_into_drafts(small_lab, app):
    lab = setup_lab(small_lab, app)
    lab.script["lessons"] = lambda data, work: {
        "lessons": [{"text": "Update the test with the default", "scope": "project", "evidence": []}],
        "proposals": [],
    }
    lab.script["review"] = lambda data, work: {
        "verdict": "approve",
        "must_fix": [],
        "follow_up": [{"title": "Improve", "why": "Follow up"}],
    }
    request = lab.run()
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    assert merge(lab)()

    def outside():
        with lab.engine.connect() as conn:
            operations = conn.scalar(
                select(func.count())
                .select_from(t.external_operation)
                .where(t.external_operation.c.request_id == request.id)
            )
        return operations, lab.github.creates, lab.github.merges[:], lab.git(lab.remote, "show-ref")

    before = outside()
    lab.resume(request)
    assert outside() == before
    with lab.engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        origin = conn.execute(
            select(t.knowledge_origin).where(t.knowledge_origin.c.request_id == request.id)
        ).one()
        draft = conn.execute(
            select(t.knowledge_version).where(t.knowledge_version.c.id == origin.version_id)
        ).one()
        event = conn.scalar(
            select(t.event.c.payload).where(
                t.event.c.project_id == lab.project, t.event.c.type == "knowledge.lessons_proposed"
            )
        )
    assert (draft.status, draft.body) == ("draft", "Update the test with the default")
    assert origin.merge_sha == row.merge["sha"]
    assert event["proposed"] == 1 and event["repositoryRead"] is True
