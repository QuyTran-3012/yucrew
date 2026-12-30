from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from aegisflow.db import tables
from aegisflow.delivery.merge_state import MergeState
from tests.api.test_schema import SHA, _add, _gate, _stage_run


def test_merge_state_validation():
    waiting = MergeState(state="waiting_github")
    assert waiting.to_row()["checkedAt"] is None
    assert (
        MergeState(state="merged", sha="a", source="external", verification="external_unverified").sha == "a"
    )
    for values in (
        {"state": "merged"},
        {"state": "waiting_github", "sha": "a"},
        {"state": "waiting_github", "source": "external"},
        {"state": "waiting_github", "verification": "verified"},
    ):
        with pytest.raises(ValidationError):
            MergeState.model_validate(values)


def test_merge_slot_and_switch(engine, db):
    from aegisflow.delivery.merge_state import intend_merge, merge_disabled_reasons, open_merge
    from aegisflow.settings import Settings

    settings = Settings(database_url="test", data_dir=Path("/tmp"), github="real", merge="on")
    with engine.begin() as conn:
        _add(conn, tables.project, id="merge-p", name="p")
        for rid in ("r1", "r2"):
            _add(
                conn,
                tables.request,
                project_id="merge-p",
                id=rid,
                key=rid,
                title="t",
                workflow="feature",
                status="pr_open",
            )
        assert merge_disabled_reasons(conn, settings) == ("restore_not_rehearsed",)
        assert merge_disabled_reasons(conn, settings.model_copy(update={"merge": "off"})) == (
            "merge_off",
            "restore_not_rehearsed",
        )
        _add(conn, tables.audit_log, action="backup.rehearsed", detail={})
        assert merge_disabled_reasons(conn, settings) == ()
        first = intend_merge(
            conn, project_id="merge-p", request_id="r1", base_sha="a", head_sha="b", receipt=None
        )
        assert first is not None and open_merge(conn, "merge-p") is not None
        assert (
            intend_merge(
                conn, project_id="merge-p", request_id="r1", base_sha="a", head_sha="b", receipt=None
            )
            == first
        )
        assert (
            intend_merge(
                conn, project_id="merge-p", request_id="r2", base_sha="a", head_sha="b", receipt=None
            )
            is None
        )
        conn.execute(
            tables.external_operation.update()
            .where(tables.external_operation.c.id == first.id)
            .values(status="unknown")
        )
        assert (
            intend_merge(
                conn, project_id="merge-p", request_id="r2", base_sha="a", head_sha="b", receipt=None
            )
            is None
        )
        conn.execute(
            tables.external_operation.update()
            .where(tables.external_operation.c.id == first.id)
            .values(status="confirmed")
        )
        assert (
            intend_merge(
                conn, project_id="merge-p", request_id="r2", base_sha="a", head_sha="b", receipt=None
            )
            is not None
        )


def test_open_close_returns_only_unsettled_close_intents(engine, db):
    from aegisflow.delivery.merge_state import intend_close, open_close

    with engine.begin() as conn:
        _add(conn, tables.project, id="close-p", name="p")
        _add(
            conn,
            tables.request,
            project_id="close-p",
            id="close-r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
        )
        _add(
            conn,
            tables.external_operation,
            project_id="close-p",
            id="close-op",
            request_id="close-r",
            kind="close_pr",
            status="intended",
            receipt={"number": 7},
        )
        opened = open_close(conn, "close-p", "close-r")
        assert opened is not None and opened.id == "close-op"
        conn.execute(tables.external_operation.update().values(status="unknown"))
        opened = open_close(conn, "close-p", "close-r")
        assert opened is not None and opened.id == "close-op"
        conn.execute(tables.external_operation.update().values(status="confirmed"))
        assert open_close(conn, "close-p", "close-r") is None
        failed = intend_close(
            conn,
            project_id="close-p",
            request_id="close-r",
            base_sha="base",
            head_sha="head",
            receipt={"number": 8, "reason": "old", "actor_id": "owner"},
        )
        conn.execute(
            tables.external_operation.update()
            .where(tables.external_operation.c.id == failed.id)
            .values(status="failed")
        )
        reused = intend_close(
            conn,
            project_id="close-p",
            request_id="close-r",
            base_sha="base",
            head_sha="head",
            receipt={"number": 8, "reason": "again", "actor_id": "owner"},
        )
        assert reused.id == failed.id and reused.status == "intended"


@pytest.mark.parametrize("same_project", [True, False])
def test_merge_slot_race(engine, db, same_project):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.delivery.merge_state import intend_merge

    with engine.begin() as conn:
        for project in ("race-a", "race-b"):
            _add(conn, tables.project, id=project, name=project)
            for rid in ("r1", "r2"):
                _add(
                    conn,
                    tables.request,
                    project_id=project,
                    id=rid,
                    key=rid,
                    title="t",
                    workflow="feature",
                    status="pr_open",
                )
    barrier = Barrier(2, timeout=10)

    def claim(project, rid):
        with engine.begin() as conn:
            barrier.wait()
            return (
                intend_merge(
                    conn, project_id=project, request_id=rid, base_sha="a", head_sha="b", receipt=None
                )
                is not None
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(claim, "race-a", "r1")
        two = pool.submit(claim, "race-a" if same_project else "race-b", "r2")
        results = (one.result(timeout=20), two.result(timeout=20))
    assert sum(results) == (1 if same_project else 2)


def test_record_external_merge_idempotent(engine, db):
    from datetime import UTC, datetime

    from aegisflow.delivery.merge_state import record_merged

    with engine.begin() as conn:
        _add(conn, tables.project, id="record-p", name="p")
        _add(conn, tables.stream_counter, project_id="record-p")
        _add(
            conn,
            tables.request,
            project_id="record-p",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
        )

        def row():
            return conn.execute(
                select(tables.request).where(tables.request.c.project_id == "record-p").with_for_update()
            ).one()

        at = datetime.now(UTC)
        original = row()
        record_merged(
            conn,
            original,
            sha="a",
            source="external",
            verification="external_unverified",
            at=at,
            actor_id=None,
        )
        record_merged(
            conn,
            original,
            sha="a",
            source="external",
            verification="external_unverified",
            at=at,
            actor_id=None,
        )
        with pytest.raises(ValueError, match="merge_conflict"):
            record_merged(
                conn,
                row(),
                sha="b",
                source="external",
                verification="external_unverified",
                at=at,
                actor_id=None,
            )
        assert row().merge["receipt"] is None
        assert row().status == "merged" and row().revision == original.revision + 1
        assert len(conn.execute(select(tables.event)).all()) == 1
        assert conn.execute(select(tables.system_record)).all() == []


def test_record_approved_merge_receipt(engine, db):
    from datetime import UTC, datetime

    from aegisflow.contracts.artifacts import SystemRecord, SystemRef, verify_system_ref
    from aegisflow.delivery.merge_state import record_merged

    with engine.begin() as conn:
        _add(conn, tables.project, id="approved-p", name="p")
        _add(conn, tables.stream_counter, project_id="approved-p")
        _add(
            conn,
            tables.request,
            project_id="approved-p",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
        )
        _add(conn, tables.actor, id="owner", kind="owner", name="Owner")
        _stage_run(conn, "approved-p", "r", "run")
        _gate(conn, "approved-p", "r", "run", kind="pr")
        _add(
            conn,
            tables.approval,
            project_id="approved-p",
            id="approval",
            request_id="r",
            gate_run_id="run",
            gate="pr",
            target_id="r",
            revision=1,
            digest=SHA,
            decision="approved",
            actor_id="owner",
        )
        row = conn.execute(
            select(tables.request).where(tables.request.c.project_id == "approved-p").with_for_update()
        ).one()
        record_merged(
            conn,
            row,
            sha="a",
            source="aegisflow",
            verification="verified",
            at=datetime.now(UTC),
            actor_id="owner",
        )
        payload = conn.execute(select(tables.system_record.c.payload)).scalar_one()
        record = SystemRecord.model_validate(payload)
        verify_system_ref(
            SystemRef.model_validate({key: payload[key] for key in SystemRef.model_fields}),
            record,
            producer="worker",
        )
        assert record.actor_id == "owner" and record.stage_run_id == "run"


def test_failed_merge_can_be_intended_again(engine, db):
    from aegisflow.delivery.merge_state import intend_merge, open_merge

    op = tables.external_operation
    with engine.begin() as conn:
        _add(conn, tables.project, id="again", name="p")
        for rid in ("r1", "r2"):
            _add(
                conn,
                tables.request,
                project_id="again",
                id=rid,
                key=rid,
                title="t",
                workflow="feature",
                status="pr_open",
            )

        def intend(rid):
            return intend_merge(
                conn, project_id="again", request_id=rid, base_sha="a", head_sha="b", receipt={"n": 1}
            )

        first = intend("r1")
        assert first is not None
        conn.execute(op.update().where(op.c.id == first.id).values(status="failed"))
        assert open_merge(conn, "again") is None
        again = intend("r1")
        assert again is not None and (again.id, again.status) == (first.id, "intended")
        conn.execute(op.update().where(op.c.id == first.id).values(status="failed"))
        assert intend("r2") is not None
        assert intend("r1") is None
        assert conn.scalar(select(op.c.status).where(op.c.id == first.id)) == "failed"


def test_paused_request_is_not_marked_merged(engine, db):
    from datetime import UTC, datetime

    from aegisflow.delivery.merge_state import record_merged

    with engine.begin() as conn:
        _add(conn, tables.project, id="paused-p", name="p")
        _add(
            conn,
            tables.request,
            project_id="paused-p",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="paused",
        )
        row = conn.execute(select(tables.request).where(tables.request.c.project_id == "paused-p")).one()
        with pytest.raises(ValueError):
            record_merged(
                conn,
                row,
                sha="a",
                source="external",
                verification="external_unverified",
                at=datetime.now(UTC),
                actor_id=None,
            )


def test_aegisflow_merge_requires_active_approval(engine, db):
    from datetime import UTC, datetime

    from aegisflow.delivery.merge_state import record_merged

    with engine.begin() as conn:
        _add(conn, tables.project, id="unapproved", name="p")
        _add(conn, tables.stream_counter, project_id="unapproved")
        _add(
            conn,
            tables.request,
            project_id="unapproved",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
        )
        row = conn.execute(select(tables.request).where(tables.request.c.project_id == "unapproved")).one()
        with pytest.raises(ValueError, match="approval_required"):
            record_merged(
                conn,
                row,
                sha=SHA,
                source="aegisflow",
                verification="verified",
                at=datetime.now(UTC),
                actor_id=None,
            )
        assert conn.scalar(select(tables.request.c.status).where(tables.request.c.id == "r")) == "pr_open"
