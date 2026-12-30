import pytest
from pydantic import ValidationError
from sqlalchemy import event, insert, select, update

from aegisflow.ask_manager.labels import label
from aegisflow.ask_manager.sources import Source, unavailable
from aegisflow.db import tables as t


def test_request_scope_movement_and_label(engine, owner, member_project, make_project, make_request):
    a = member_project("A")
    b = make_project("B")
    good = make_request(a, title='<a href="https://example.invalid">Title</a>')
    foreign = make_request(b)
    sources = tuple(
        Source(kind="request", project_id=p, source_id=i)
        for p, i in ((a, good), (b, foreign), (a, foreign), (a, "invented"))
    )
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == good).values(status="merged"))
        assert set(unavailable(conn, owner, sources)) == set(sources[1:])
        labels = label(conn, (sources[0], sources[3]))
        assert len(labels) == 1
        assert labels[0].route is not None
        assert "example.invalid" not in labels[0].route
        assert labels[0].request_key is not None
        assert labels[0].request_key in labels[0].route


def test_unknown_kind_rejected():
    with pytest.raises(ValidationError):
        Source.model_validate({"kind": "unknown", "project_id": None, "source_id": "id"})


def test_many_requests_use_one_query_per_kind(engine, owner, member_project, make_request):
    project = member_project("A")
    request = make_request(project)
    sources = tuple(
        Source(kind="request", project_id=project, source_id=request, version=str(i)) for i in range(200)
    )
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        with engine.connect() as conn:
            assert unavailable(conn, owner, sources) == ()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert sum("FROM request" in statement for statement in statements) == 1


def test_documents_require_current_digest(engine, owner, member_project):
    project = member_project("A")
    good = Source(kind="document", project_id=project, source_id="one", digest="current")
    stale = Source(kind="document", project_id=project, source_id="two", digest="old")
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="one",
                kind="document",
                project_id=project,
                source_id="one",
                part=0,
                version="1",
                digest="current",
                title="title",
                body="body",
                tags=[],
                source_at="2026-12-27T00:00:00Z",
            )
        )
        assert unavailable(conn, owner, (good, stale)) == (stale,)


def test_membership_revoked_after_resolve(engine, owner, member_project, make_request):
    from sqlalchemy import delete

    from aegisflow.ask_manager.access import resolve

    project = member_project("A")
    request = make_request(project)
    source = Source(kind="request", project_id=project, source_id=request)
    with engine.connect() as conn:
        assert resolve(conn, owner, None).project_ids == (project,)
        conn.commit()
        with engine.begin() as other:
            other.execute(delete(t.project_member).where(t.project_member.c.project_id == project))
        assert unavailable(conn, owner, (source,)) == (source,)


def test_run_label_uses_existing_request_route(engine, owner, member_project, make_request):
    from tests.orchestration.conftest import REGISTRY

    project = member_project("A")
    request = make_request(project)
    stage = REGISTRY.workflows["feature"].final.stages[0]
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id="run-label",
                request_id=request,
                stage_id=stage,
                scope="request",
                step_index=0,
                run_no=1,
                status="running",
                revision=1,
            )
        )
        source = Source(kind="stage_run", project_id=project, source_id="run-label")
        labels = label(conn, (source,))
        assert len(labels) == 1
        assert labels[0].run_no == 1
        assert labels[0].route is not None
        assert labels[0].route.startswith("/runs/")


def every_source(engine, project, seed_gate, kb):
    """Một nguồn dùng được cho từng loại."""
    gate = seed_gate(project)
    with engine.begin() as conn:
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == gate.request_id)).first()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).first()
        artifact = conn.execute(
            update(t.artifact)
            .where(t.artifact.c.request_id == gate.request_id)
            .values(content=None, media_type="application/octet-stream")
            .returning(t.artifact)
        ).first()
        assert run and attempt and artifact
        decision_id = "decision-label"
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project,
                id=decision_id,
                request_id=gate.request_id,
                revision=1,
                code="retry",
                cause="test",
                action="retry",
                remaining_retries=1,
            )
        )
        audit_id = conn.execute(
            insert(t.audit_log)
            .values(project_id=project, action="read", detail={})
            .returning(t.audit_log.c.id)
        ).scalar_one()
        incident_id = "incident-label"
        conn.execute(insert(t.incident).values(id=incident_id, kind="test", subject="Incident title"))
        version = "a" * 64
        conn.execute(
            insert(t.agent_snapshot).values(
                version=version,
                base_version=version,
                content_digest=version,
                content={},
                subject={"name": "Agent title"},
                origin="installed",
            )
        )
        evaluation_id = "b" * 64
        conn.execute(
            insert(t.evaluation_run).values(
                id=evaluation_id,
                case_id="case",
                case_version="1",
                case_digest="c" * 64,
                split="train",
                subject_version=version,
                subject={},
                evidence_kind="simulated",
                verdict="passed",
                recorded_at="2026-12-27T00:00:00Z",
            )
        )
        shared = kb.live(None)
        conn.execute(
            insert(t.ask_library).values(
                id="doc",
                kind="document",
                project_id=project,
                source_id="doc",
                part=0,
                version="1",
                digest="current",
                title="title",
                body="body",
                tags=[],
                source_at="2026-12-27T00:00:00Z",
            )
        )
        sources = (
            Source(kind="request", project_id=project, source_id=gate.request_id),
            Source(kind="stage_run", project_id=project, source_id=run.id),
            Source(kind="attempt", project_id=project, source_id=attempt.id),
            Source(kind="artifact", project_id=project, source_id=artifact.id, digest=artifact.sha256),
            Source(kind="decision", project_id=project, source_id=decision_id),
            Source(kind="audit", project_id=project, source_id=str(audit_id)),
            Source(kind="incident", project_id=None, source_id=incident_id),
            Source(kind="knowledge", project_id=None, source_id=shared.version_id, digest=shared.digest),
            Source(kind="agent_version", project_id=None, source_id=version),
            Source(kind="evaluation", project_id=None, source_id=evaluation_id),
            Source(kind="document", project_id=project, source_id="doc", digest="current"),
            Source(kind="project_figures", project_id=project, source_id=project),
            Source(kind="system_figures", project_id=None, source_id="today"),
        )
    return sources, attempt.id, shared.source_id


def test_label_covers_every_source_kind(engine, owner, member_project, seed_gate, kb):
    """Mỗi nguồn hợp lệ có nhãn tại đúng trang, không lấy text làm đường dẫn."""
    project = member_project("A")
    sources, attempt, knowledge = every_source(engine, project, seed_gate, kb)
    with engine.connect() as conn:
        labels = label(conn, sources)

    by_kind = {item.kind: item for item in labels}
    assert set(by_kind) == {source.kind for source in sources}
    assert by_kind["stage_run"].route is not None
    assert by_kind["request"].route == f"/requests/REQ-001?project={project}"
    assert by_kind["stage_run"].route.startswith("/runs/REQ-001?project=")
    assert by_kind["attempt"].route == f"{by_kind['stage_run'].route}&attemptId={attempt}"
    assert by_kind["artifact"].route == by_kind["attempt"].route
    assert by_kind["decision"].route == by_kind["request"].route
    assert by_kind["agent_version"].route == "/workspace/agents?tab=history"
    assert by_kind["knowledge"].route == f"/knowledge?source={knowledge}&scope=shared"
    assert by_kind["evaluation"].route == "/evaluations?tab=cases&case=case&version=1"
    assert by_kind["project_figures"].route == f"/fleet?project={project}"
    assert by_kind["system_figures"].route == "/manager"
    assert by_kind["document"].title is None and by_kind["document"].route is None
    assert "Incident title" == by_kind["incident"].title


def test_every_kind_has_a_usable_source_and_refused_twins(
    engine, owner, member_project, make_project, seed_gate, kb
):
    project, foreign = member_project("A"), make_project("B")
    sources, _, _ = every_source(engine, project, seed_gate, kb)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="reader", kind="manager", name="reader"))
        conn.execute(insert(t.project_member).values(actor_id="reader", project_id=project))
        for good in sources:
            bad = [good.model_copy(update={"source_id": good.source_id + "\x00"})]
            if good.kind not in ("document", "system_figures"):
                bad.append(good.model_copy(update={"source_id": "missing"}))
            bad.append(good.model_copy(update={"project_id": foreign}))
            result = unavailable(conn, owner, (good, *bad))
            assert set(result) == set(bad), good.kind
            assert label(conn, tuple(bad)) == () or good.kind == "document", good.kind
        owner_only = {"incident", "agent_version", "evaluation", "system_figures"}
        refused = unavailable(conn, "reader", sources)
        assert {source.kind for source in refused} == owner_only
        assert unavailable(conn, "nobody", sources) == tuple(sorted(sources))


def test_shared_knowledge_is_available_to_member(engine, owner, kb, member_project):
    from sqlalchemy import insert

    project = member_project("A")
    live = kb.live(None)
    source = Source(kind="knowledge", project_id=None, source_id=live.version_id, digest=live.digest)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="reader", kind="manager", name="reader"))
        conn.execute(insert(t.project_member).values(actor_id="reader", project_id=project))
        assert unavailable(conn, "reader", (source,)) == ()


def test_artifact_digest_content_and_superseded(engine, owner, member_project, seed_gate):
    from sqlalchemy import insert, select

    from tests.api.conftest import artifact_row

    project = member_project("A")
    gate = seed_gate(project)
    with engine.begin() as conn:
        original = conn.execute(select(t.artifact).where(t.artifact.c.request_id == gate.request_id)).first()
        assert original is not None
        row = artifact_row(
            project,
            gate.request_id,
            original.stage_run_id,
            original.attempt_id,
            "lessons",
            id="evidence",
            content={"lessons": []},
        )
        conn.execute(insert(t.artifact).values(row))
        good = Source(kind="artifact", project_id=project, source_id="evidence", digest=str(row["sha256"]))
        wrong = good.model_copy(update={"digest": "wrong"})
        assert unavailable(conn, owner, (good, wrong)) == (wrong,)
        conn.execute(update(t.artifact).where(t.artifact.c.id == "evidence").values(content=None))
        assert unavailable(conn, owner, (good,)) == (good,)
        conn.execute(update(t.artifact).where(t.artifact.c.id == "evidence").values(content={"lessons": []}))
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == original.stage_run_id).values(reason="superseded")
        )
        assert unavailable(conn, owner, (good,)) == (good,)


def test_knowledge_digest_and_revocation(engine, owner, kb, member_project):
    from tests.knowledge.test_revoke import withdraw

    project = member_project("A")
    live = kb.live(project)
    source = Source(kind="knowledge", project_id=project, source_id=live.version_id, digest=live.digest)
    wrong = source.model_copy(update={"digest": "wrong"})
    with engine.connect() as conn:
        assert unavailable(conn, owner, (source, wrong)) == (wrong,)
        conn.commit()
        withdraw(engine, kb, project, live, "rights")
        assert unavailable(conn, owner, (source,)) == (source,)
