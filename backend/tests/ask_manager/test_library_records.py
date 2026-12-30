from datetime import UTC, datetime

from sqlalchemy import insert, update

from aegisflow.ask_manager import library_sources as sources
from aegisflow.db import tables as t

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def test_closed_incident_only(db, engine):
    with engine.begin() as conn:
        conn.execute(
            insert(t.incident).values(id="incident-test", kind="disk_low", subject="disk", opened_at=NOW)
        )
        assert not sources.incidents(conn, NOW)
        conn.execute(update(t.incident).where(t.incident.c.id == "incident-test").values(closed_at=NOW))
        drafts = sources.incidents(conn, NOW)
        assert len(drafts) == 1
        assert drafts[0].source_id == "incident-test"
        assert drafts[0].project_id is None


def test_empty_record_sources(db, engine):
    with engine.connect() as conn:
        assert sources.decisions(conn, NOW) == ()
        assert sources.agent_changes(conn, NOW) == ()


def test_sync_twice_and_failed_source_preserves_rows(db, engine, monkeypatch):
    from sqlalchemy import select

    from aegisflow.orchestration.worker import WorkerService

    with engine.begin() as conn:
        conn.execute(
            insert(t.incident).values(
                id="closed-test", kind="disk_low", subject="disk", opened_at=NOW, closed_at=NOW
            )
        )
        drafts = sources.incidents(conn, NOW)
        assert sources.sync(conn, "incident", drafts, NOW) == (1, 0)
        assert sources.sync(conn, "incident", drafts, NOW) == (0, 0)

    def fail(conn, now):
        raise RuntimeError("failed")

    monkeypatch.setattr(sources, "incidents", fail)
    worker = object.__new__(WorkerService)
    worker.engine = engine
    worker._failed = False
    worker._library()
    with engine.connect() as conn:
        row = conn.execute(select(t.ask_library).where(t.ask_library.c.source_id == "closed-test")).one()
        assert row.withdrawn_at is None
    assert worker._failed


def test_failed_run_needs_later_success_and_is_scoped(
    engine, owner, member_project, make_project, make_request
):
    from pathlib import Path

    from aegisflow.ask_manager.access import resolve
    from aegisflow.ask_manager.library import find
    from aegisflow.orchestration.registry import load_registry

    stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
    project = member_project("A")
    other = make_project("B")
    for target in (project, other):
        request = make_request(target)
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=target,
                    id="failed",
                    request_id=request,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="failed",
                    queued_at=NOW,
                )
            )
            assert all(d.project_id != target for d in sources.incidents(conn, NOW))
            conn.execute(
                insert(t.stage_run).values(
                    project_id=target,
                    id="failed-again",
                    request_id=request,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="failed",
                    queued_at=NOW,
                )
            )
            assert all(d.project_id != target for d in sources.incidents(conn, NOW))
            conn.execute(
                insert(t.stage_run).values(
                    project_id=target,
                    id="success",
                    request_id=request,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="succeeded",
                    queued_at=NOW,
                )
            )
            drafts = sources.incidents(conn, NOW)
            assert any(d.project_id == target and d.source_id == "failed" for d in drafts)
    with engine.begin() as conn:
        sources.sync(conn, "incident", sources.incidents(conn, NOW), NOW)
        found = find(conn, resolve(conn, owner, project), "solved failure")
        assert found.pieces
        assert all(piece.source.project_id == project for piece in found.pieces)


def test_incident_source_query_count_is_constant(db, engine):
    from sqlalchemy import delete, event

    count = 0

    def before(*args):
        nonlocal count
        count += 1

    with engine.begin() as conn:
        conn.execute(
            insert(t.incident),
            [
                dict(id=f"i-{i}", kind="disk_low", subject="disk", opened_at=NOW, closed_at=NOW)
                for i in range(2000)
            ],
        )
        conn.execute(delete(t.incident).where(t.incident.c.id.in_([f"i-{i}" for i in range(200, 2000)])))
        event.listen(conn, "before_cursor_execute", before)
        assert len(sources.incidents(conn, NOW)) == 200
        first = count
        event.remove(conn, "before_cursor_execute", before)
        conn.execute(
            insert(t.incident),
            [
                dict(id=f"i-{i}", kind="disk_low", subject="disk", opened_at=NOW, closed_at=NOW)
                for i in range(200, 2000)
            ],
        )
        count = 0
        event.listen(conn, "before_cursor_execute", before)
        assert len(sources.incidents(conn, NOW)) == 2000
        assert count == first
        event.remove(conn, "before_cursor_execute", before)


def test_prompt_change_excludes_prompt_and_is_owner_only(db, engine, owner, settings):
    from pathlib import Path

    from aegisflow.ask_manager.access import Scope
    from aegisflow.ask_manager.library import find
    from aegisflow.context import agent_versions as av

    original = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    stage = next(iter(av.materialize(original).config.prompts))
    prompt = "A distinctive private prompt line."
    edited = av.apply_changes(original, av.Changes(prompts={stage: prompt}))
    with engine.begin() as conn:
        for revision, bundle in enumerate((original, edited), 1):
            av.save(conn, bundle, "installed" if revision == 1 else "edited", original.version)
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=revision,
                    subject_version=bundle.version,
                    snapshot_version=bundle.version,
                    subject=bundle.subject.model_dump(mode="json"),
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key=f"test-{revision}",
                    created_at=NOW,
                )
            )
        drafts = sources.agent_changes(conn, NOW)
        assert len(drafts) == 2
        assert stage in drafts[1].body and "prompt changed" in drafts[1].body
        assert prompt not in drafts[1].body
        sources.sync(conn, "agent_change", drafts, NOW)
        owner_scope = Scope(actor_id=owner, is_owner=True, project_id=None, project_ids=())
        manager_scope = Scope(actor_id=owner, is_owner=False, project_id=None, project_ids=())
        assert find(conn, owner_scope, "prompt changed").pieces
        assert not find(conn, manager_scope, "prompt changed").pieces


def test_approval_comment_is_masked_in_library(engine, owner, member_project, seed_gate):
    from sqlalchemy import select

    project = member_project("A")
    gate = seed_gate(project)
    secret = "sk-" + "a" * 48
    with engine.begin() as conn:
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="approval",
                request_id=gate.request_id,
                gate_run_id=gate.gate_run_id,
                gate=gate.kind,
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
                comment=secret,
                decided_at=NOW,
            )
        )
        drafts = sources.decisions(conn, NOW)
        assert len(drafts) == 1 and drafts[0].project_id == project
        assert (secret not in drafts[0].body) is True
        sources.sync(conn, "decision", drafts, NOW)
        row = conn.execute(select(t.ask_library).where(t.ask_library.c.source_id == "approval")).one()
        assert (secret not in row.body) is True


def test_old_records_leave_and_superseded_decisions_never_enter(engine, owner, member_project, seed_gate):
    from datetime import timedelta

    project = member_project("A")
    gate = seed_gate(project)
    late = NOW + timedelta(days=sources.RECORD_DAYS, seconds=1)
    with engine.begin() as conn:
        for number, kind in enumerate(("disk_low", "something_new")):
            conn.execute(
                insert(t.incident).values(
                    id=f"old-{number}", kind=kind, subject="x", opened_at=NOW, closed_at=NOW
                )
            )
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="approval",
                request_id=gate.request_id,
                gate_run_id=gate.gate_run_id,
                gate=gate.kind,
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
                decided_at=NOW,
            )
        )
        assert len(sources.incidents(conn, NOW)) == 2 and len(sources.decisions(conn, NOW)) == 1
        sources.sync(conn, "incident", sources.incidents(conn, NOW), NOW)
        assert sources.sync(conn, "incident", sources.incidents(conn, late), late) == (0, 2)
        assert sources.decisions(conn, late) == ()
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == gate.gate_run_id).values(reason="superseded")
        )
        assert sources.decisions(conn, NOW) == ()


def test_broken_snapshot_is_a_sentence(db, engine, owner, settings, monkeypatch):
    from pathlib import Path

    from aegisflow.context import agent_versions as av

    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=bundle.version,
                snapshot_version=bundle.version,
                subject=bundle.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="why",
                actor_id=owner,
                command_key="one",
                created_at=NOW,
            )
        )

        def broken(row):
            raise av.AgentVersionError("snapshot_corrupt")

        monkeypatch.setattr(av, "load", broken)
        (draft,) = sources.agent_changes(conn, NOW)
        assert draft.body.endswith("Snapshot could not be loaded.")
