import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config
from aegisflow.knowledge import catalog, publish
from aegisflow.knowledge.catalog import KnowledgeRefused
from aegisflow.knowledge.served import served

SHA = "c" * 40


def refused(code, action, *args, **kwargs):
    with pytest.raises(KnowledgeRefused) as error:
        action(*args, **kwargs)
    assert error.value.code == code


def bodies(engine, project, stack="python", version=None):
    with engine.connect() as conn:
        return [item.entry.body for item in served(conn, project, stack, version).versions]


def row(engine, table, id_):
    with engine.connect() as conn:
        return conn.execute(select(table).where(table.c.id == id_)).one()


def rejected(engine, statement, message):
    with pytest.raises(IntegrityError, match=message), engine.begin() as conn:
        conn.execute(statement)


def evaluation(engine, digest, *, verdict="passed", origin=None, at=0):
    values = dict(
        id=uuid.uuid4().hex * 2,
        case_id="case",
        case_version="1",
        case_digest="d" * 64,
        split="train",
        subject_version=digest,
        subject={},
        evidence_kind="simulated",
        verdict=verdict,
        recorded_at=datetime(2026, 12, 24, at, tzinfo=UTC),
        **(origin or {}),
    )
    with engine.begin() as conn:
        conn.execute(insert(t.evaluation_run).values(**values))
    return values["id"]


@pytest.mark.parametrize(
    "values",
    [
        {"title": "other"},
        {"tags": ["other"]},
        {"body": "other"},
        {"digest": "e" * 64},
        {"number": 7},
        {"parent_id": None, "created_at": datetime(2020, 1, 1, tzinfo=UTC)},
    ],
)
def test_content_changed_by_direct_sql_is_refused(engine, kb, make_project, values):
    draft = kb.create(make_project("p"))
    # Kèm một bước trạng thái hợp lệ, để lỗi chỉ có thể do nội dung đổi.
    change = update(t.knowledge_version).values(status="pending", revision=2)
    rejected(engine, change.values(**values), "knowledge_immutable")
    with engine.begin() as conn:
        conn.execute(change)
    rejected(engine, t.knowledge_version.delete(), "knowledge_immutable")
    assert row(engine, t.knowledge_version, draft.version_id).body == "alpha beta"


def test_history_rows_and_source_identity_never_change(engine, kb, make_project):
    draft = kb.live(make_project("p"))
    rejected(engine, update(t.knowledge_origin).values(path="other"), "knowledge_immutable")
    rejected(engine, t.knowledge_origin.delete(), "knowledge_immutable")
    rejected(engine, update(t.knowledge_decision).values(revision=9), "knowledge_immutable")
    rejected(
        engine,
        update(t.knowledge_source).values(project_id=None, revision=t.knowledge_source.c.revision + 1),
        "knowledge_immutable",
    )
    assert row(engine, t.knowledge_source, draft.source_id).served_version_id == draft.version_id


def test_status_only_moves_along_allowed_steps(engine, kb, make_project):
    draft = kb.create(make_project("p"))
    order = ("draft", "pending", "approved", "published", "revoked")
    allowed = {"draft": "pending", "pending": "approved", "approved": "published", "published": "revoked"}
    for current in order:
        for target in order:
            if target != "revoked" and target != allowed.get(current) or current == "revoked":
                rejected(
                    engine,
                    update(t.knowledge_version).values(
                        status=target, revision=t.knowledge_version.c.revision + 1
                    ),
                    "knowledge_step",
                )
        if current in allowed:
            with engine.begin() as conn:
                conn.execute(
                    update(t.knowledge_version).values(
                        status=allowed[current], revision=t.knowledge_version.c.revision + 1
                    )
                )
    assert row(engine, t.knowledge_version, draft.version_id).status == "revoked"


def test_database_refuses_a_ready_made_version_and_an_unpublished_pointer(engine, kb, make_project):
    draft = kb.create(make_project("p"))
    values = dict(source_id=draft.source_id, number=2, title="t", body="b", digest="a" * 64)
    rejected(
        engine,
        insert(t.knowledge_version).values(id="x", status="published", **values),
        "knowledge_not_draft",
    )
    rejected(
        engine,
        update(t.knowledge_source).values(served_version_id=draft.version_id, revision=2),
        "knowledge_not_published",
    )


def test_approve_takes_exactly_the_reviewed_digest_and_revision(engine, kb, make_project):
    project = make_project("p")
    first = kb.create(project)
    second = kb.add(project, first.source_id, "gamma")
    approve = dict(actor_id=kb.owner)
    with engine.begin() as conn:
        args = (conn, project, second.version_id)
        refused("not_pending", publish.approve, *args, digest=second.digest, revision=1, **approve)
        publish.submit(*args, digest=second.digest, revision=1, hold_reason="rule_conflict")
        refused("stale_digest", publish.approve, *args, digest=first.digest, revision=2, **approve)
        refused("stale_revision", publish.approve, *args, digest=second.digest, revision=1, **approve)
        publish.approve(*args, digest=second.digest, revision=2, **approve)
    saved = row(engine, t.knowledge_version, second.version_id)
    assert (saved.status, saved.revision, saved.parent_id) == ("approved", 3, first.version_id)
    assert saved.hold_reason == "rule_conflict"
    with engine.connect() as conn:
        decision = conn.execute(select(t.knowledge_decision)).one()
    assert (decision.action, decision.version_id, decision.digest, decision.revision, decision.actor_id) == (
        "approve",
        second.version_id,
        second.digest,
        2,
        kb.owner,
    )


def test_only_the_owner_decides(engine, kb, make_project):
    project = make_project("p")
    draft = kb.create(project)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="w", kind="worker", name="w"))
        publish.submit(conn, project, draft.version_id, digest=draft.digest, revision=1)
        refused(
            "not_owner",
            publish.approve,
            conn,
            project,
            draft.version_id,
            digest=draft.digest,
            revision=2,
            actor_id="w",
        )


def test_publish_needs_a_passed_run_of_this_digest_or_acceptance(engine, kb, make_project):
    project = make_project("p")
    draft = kb.approve(project, kb.create(project))
    evaluation(engine, "f" * 64)
    refused("not_measured", kb.release, project, draft, accept=False)
    evaluation(engine, draft.digest, verdict="failed")
    refused("evaluation_not_passed", kb.release, project, draft, accept=False)
    # "Chưa đo" không dùng để bỏ qua kết quả trượt.
    refused("evaluation_not_passed", kb.release, project, draft, accept=True)
    assert bodies(engine, project) == []
    passed = evaluation(engine, draft.digest, at=1)
    kb.release(project, draft, accept=True)
    assert bodies(engine, project) == ["alpha beta"]
    with engine.connect() as conn:
        decision = conn.execute(
            select(t.knowledge_decision).where(t.knowledge_decision.c.action == "publish")
        )
        saved = decision.one()
    assert (saved.evaluation_run_id, saved.accepted_unmeasured) == (passed, False)


def test_unmeasured_acceptance_is_recorded(engine, kb, make_project):
    kb.live(make_project("p"))
    with engine.connect() as conn:
        saved = conn.execute(
            select(t.knowledge_decision).where(t.knowledge_decision.c.action == "publish")
        ).one()
    assert (saved.evaluation_run_id, saved.accepted_unmeasured) == (None, True)


def test_run_of_another_project_does_not_count(engine, kb, make_project, commit_case):
    other = commit_case()
    project = make_project("p")
    draft = kb.approve(project, kb.create(project))
    origin = dict(project_id=other.p, request_id=other.r, attempt_id=other.lease.attempt_id)
    evaluation(engine, draft.digest, origin=origin)
    refused("not_measured", kb.release, project, draft, accept=False)


@pytest.mark.parametrize("in_database", [False, True])
def test_index_failure_keeps_the_old_version_served(engine, kb, make_project, in_database):
    project = make_project("p")
    first = kb.live(project, "old text")
    second = kb.approve(project, kb.add(project, first.source_id, "new text"))
    seen = []

    def broken(conn, version_row):
        seen.append((version_row.id, conn.scalar(select(t.knowledge_source.c.served_version_id))))
        if in_database:
            conn.execute(text("SELECT 1 / 0"))
        raise RuntimeError("private content")

    # Bên gọi bắt lỗi rồi vẫn commit: bản cũ phải còn nguyên.
    with engine.begin() as conn:
        with pytest.raises(KnowledgeRefused) as error:
            publish.publish(
                conn,
                project,
                second.version_id,
                digest=second.digest,
                revision=3,
                source_revision=2,
                actor_id=kb.owner,
                index=broken,
                accept_unmeasured=True,
            )
    assert error.value.code == "index_failed" and error.value.__cause__ is None
    assert seen == [(second.version_id, second.version_id)]
    assert bodies(engine, project) == ["old text"]
    assert row(engine, t.knowledge_version, second.version_id).status == "approved"
    kb.release(project, second, source_revision=2)
    assert bodies(engine, project) == ["new text"]


def test_two_publishes_at_once_have_one_winner(engine, kb, make_project):
    project = make_project("p")
    first = kb.approve(project, kb.create(project, "one"))
    second = kb.approve(project, kb.add(project, first.source_id, "two"))
    barrier = threading.Barrier(2, timeout=10)

    def run(draft):
        barrier.wait()
        try:
            kb.release(project, draft)
            return "won"
        except KnowledgeRefused as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, (first, second), timeout=20))
    assert sorted(results) == ["stale_revision", "won"]
    winner, loser = (first, second) if results[0] == "won" else (second, first)
    assert row(engine, t.knowledge_source, first.source_id).served_version_id == winner.version_id
    assert row(engine, t.knowledge_version, loser.version_id).status == "approved"


def lesson(kb, project, **origin):
    new = catalog.NewSource(project_id=project, kind="lesson", owner_id=kb.owner, stacks=("python",))
    return new, kb.content(), catalog.LessonOrigin(project_id=project, merge_sha=SHA, **origin)


def lesson_origin(engine, case, kind="plan"):
    with engine.connect() as conn:
        artifact = conn.scalar(
            select(t.artifact.c.id).where(t.artifact.c.request_id == case.r, t.artifact.c.kind == kind)
        )
    return dict(request_id=case.r, artifact_id=artifact)


def origins(engine, version_id):
    table = t.knowledge_origin
    with engine.connect() as conn:
        return conn.execute(
            select(table.c.project_id, table.c.request_id, table.c.merge_sha, table.c.artifact_id)
            .where(table.c.version_id == version_id)
            .order_by(table.c.seq)
        ).all()


def test_repeated_lesson_adds_its_origin_once(engine, kb, commit_case):
    case, other = commit_case(), commit_case()
    new, content, origin = lesson(kb, case.p, **lesson_origin(engine, case))
    again = origin.model_copy(update={"merge_sha": "d" * 40})
    foreign = catalog.LessonOrigin(project_id=other.p, merge_sha=SHA, **lesson_origin(engine, other))
    with engine.begin() as conn:
        draft = catalog.create_source(conn, new, content, origin)
        for _ in range(2):
            catalog.add_origin(conn, case.p, draft.version_id, again)
        refused("missing", catalog.add_origin, conn, case.p, draft.version_id, foreign)
        refused("missing", catalog.add_origin, conn, other.p, draft.version_id, foreign)
    assert [item.merge_sha for item in origins(engine, draft.version_id)] == [SHA, "d" * 40]


def test_lesson_stays_in_its_project_until_the_owner_shares_it(engine, kb, commit_case, make_project):
    case, elsewhere = commit_case(), make_project("elsewhere")
    new, content, origin = lesson(kb, case.p, **lesson_origin(engine, case))
    shared = new.model_copy(update={"project_id": None})
    with engine.begin() as conn:
        refused("lesson_not_shareable", catalog.create_source, conn, shared, content, origin)
        draft = catalog.create_source(conn, new, content, origin)
    kb.release(case.p, kb.approve(case.p, draft))
    assert (bodies(engine, case.p), bodies(engine, elsewhere)) == (["alpha beta"], [])
    with engine.begin() as conn:

        def share(project):
            return publish.share(
                conn, project, draft.version_id, digest=draft.digest, revision=4, actor_id=kb.owner
            )

        refused("missing", share, elsewhere)
        copy = share(case.p)
        refused("already_shared", share, case.p)
    assert bodies(engine, elsewhere) == []  # bản dùng chung phải duyệt lại
    assert row(engine, t.knowledge_version, copy.version_id).parent_id == draft.version_id
    assert origins(engine, copy.version_id) == origins(engine, draft.version_id) != []
    kb.release(None, kb.approve(None, copy))
    assert bodies(engine, elsewhere) == ["alpha beta"]
    assert row(engine, t.knowledge_source, draft.source_id).project_id == case.p
    rejected(
        engine,
        insert(t.knowledge_source).values(id="x", key="x", kind="lesson", owner_id=kb.owner),
        "ck_knowledge_source_scope",
    )


def test_second_learn_run_of_the_same_merge_is_refused(engine, make_project, make_request):
    project = make_project("p")
    key = (project, make_request(project), SHA)
    barrier = threading.Barrier(2, timeout=10)

    def run(_):
        try:
            with engine.begin() as conn:
                barrier.wait()
                catalog.start_learning(conn, *key, "1")
            return "started"
        except KnowledgeRefused as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2), timeout=20)) == ["already_learned", "started"]
    with engine.begin() as conn:
        refused("already_learned", catalog.start_learning, conn, *key, "1")
        catalog.start_learning(conn, *key, "2")


def test_other_project_answers_like_an_unknown_one(engine, kb, make_project):
    mine, other = make_project("mine"), make_project("other")
    kb.live(mine, "same words", key="same")
    before = bodies(engine, mine)
    foreign = kb.live(other, "same words", key="same")
    open_draft = kb.create(other, "same words")
    assert bodies(engine, mine) == before == ["same words"]
    assert bodies(engine, make_project("empty")) == []

    def codes(version_id, source_id):
        result = []
        digest, revision = foreign.digest, 1
        with engine.begin() as conn:
            target = (conn, mine, version_id)
            file = catalog.CorpusFile(path="a.md")
            for action in (
                lambda: publish.submit(*target, digest=digest, revision=revision),
                lambda: publish.approve(*target, digest=digest, revision=revision, actor_id=kb.owner),
                lambda: publish.share(*target, digest=digest, revision=revision, actor_id=kb.owner),
                lambda: catalog.create_draft(conn, mine, source_id, kb.content(), file),
            ):
                with pytest.raises(KnowledgeRefused) as error:
                    action()
                result.append((error.value.code, str(error.value)))
        return result

    unknown = codes("nope", "nope")
    assert unknown == [("missing", "missing")] * 4
    assert codes(foreign.version_id, foreign.source_id) == unknown
    assert codes(open_draft.version_id, open_draft.source_id) == unknown
    with engine.connect() as conn:
        refused("missing", served, conn, "nope", "python", None)


def test_served_follows_stack_and_version_range(engine, kb, make_project):
    project = make_project("p")
    kb.live(project, "ranged", version_range=("3.10", "3.12"))
    kb.live(None, "shared", stacks=("python", "java"))
    assert sorted(bodies(engine, project, version="3.12")) == ["ranged", "shared"]
    assert bodies(engine, project, version="3.13") == ["shared"]
    assert bodies(engine, project) == ["shared"]
    assert bodies(engine, project, "java") == ["shared"]
    assert bodies(engine, project, "rust") == []


def test_migration_down_and_up_with_data(engine, kb, make_project):
    project = make_project("Survivor")
    kb.live(project)
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0015_evaluations")
        assert conn.scalar(text("SELECT to_regclass('knowledge_source')")) is None
        assert conn.scalar(select(t.project.c.name).where(t.project.c.id == project)) == "Survivor"
        command.upgrade(alembic_config(conn), "head")
    assert bodies(engine, project) == []
    kb.live(project, "after")
    assert bodies(engine, project) == ["after"]
