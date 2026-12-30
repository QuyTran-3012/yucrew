from datetime import timedelta

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.design.origins import preview_target, still_allowed
from tests.api.conftest import *  # noqa: F401,F403
from tests.api.test_previews import preview_gate as _preview_gate

preview_gate = _preview_gate


@pytest.mark.parametrize(
    "change",
    ["decision", "version", "revision", "expiry", "archived", "closed", "run", "unknown", "request_revision"],
)
def test_permission_tracks_exact_gate(engine, preview_gate, change):
    from aegisflow.api.previews import request_preview

    gate = preview_gate
    with engine.begin() as conn:
        grant = request_preview(conn, gate.project_id, gate.request_id, install_id="test-previews")
        row = conn.execute(select(t.preview)).one()
        assert still_allowed(conn, row)
        if change == "decision":
            conn.execute(
                insert(t.approval).values(
                    project_id=gate.project_id,
                    id="decision",
                    request_id=gate.request_id,
                    gate_run_id=gate.gate_run_id,
                    gate="design",
                    decision="approved",
                    revision=1,
                    digest=gate.digest,
                    target_id=gate.request_id,
                    actor_id=conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner")),
                )
            )
        elif change == "version":
            conn.execute(
                update(t.gate).where(t.gate.c.gate_run_id == gate.gate_run_id).values(digest="f" * 64)
            )
        elif change in ("revision", "request_revision"):
            table = t.gate if change == "revision" else t.request
            conn.execute(update(table).values(revision=table.c.revision + 1))
        elif change == "expiry":
            assert not still_allowed(conn, row, now=row.expires_at + timedelta(seconds=1))
            return
        elif change == "archived":
            conn.execute(update(t.repository_binding).values(archived_at=func.now()))
        elif change == "closed":
            conn.execute(update(t.request).values(status="cancelled"))
        elif change == "run":
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.id == gate.gate_run_id).values(status="succeeded")
            )
        else:
            conn.execute(update(t.gate).values(kind="plan"))
        assert not still_allowed(conn, row)
        assert grant.token is not None


def test_pr_uses_browser_qa_named_by_gate_evidence(engine, preview_gate, add_artifact):
    gate = preview_gate
    qa = add_artifact(gate, "browser_qa", {"passed": True}, head_sha="b" * 40)
    add_artifact(
        gate, "evidence", {"browser_qa_id": qa, "head_sha": "b" * 40}, sha256="e" * 64, head_sha="b" * 40
    )
    with engine.begin() as conn:
        conn.execute(update(t.gate).values(kind="pr", digest="e" * 64))
        conn.execute(update(t.request).values(status="pr_open"))
        target = preview_target(conn, gate.project_id, gate.request_id)
        assert not isinstance(target, str)
        assert target.target == "candidate" and target.artifact_id == qa
        conn.execute(update(t.artifact).where(t.artifact.c.id == qa).values(head_sha="c" * 40))
        assert isinstance(preview_target(conn, gate.project_id, gate.request_id), str)


def test_new_check_version_revokes_old_gate_without_retargeting(engine, preview_gate, add_artifact):
    from aegisflow.api.previews import request_preview

    gate = preview_gate
    with engine.begin() as conn:
        request_preview(conn, gate.project_id, gate.request_id, install_id="test-previews")
        row = conn.execute(select(t.preview)).one()
        assert still_allowed(conn, row)
    add_artifact(gate, "design_check", {"passed": True}, sha256="d" * 64, head_sha="c" * 40)
    with engine.connect() as conn:
        assert not still_allowed(conn, row)
