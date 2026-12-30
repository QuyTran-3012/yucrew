"""Lịch sử đổi CLI cũ vẫn đọc được sau khi bỏ đường chuyển mới."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from aegisflow.orchestration.attempts import Grant, Refused, authorize_extra_attempt
from tests.orchestration.conftest import REGISTRY


def test_old_cli_switch_history_and_retry_total(client, signed_in, member_project, make_request, engine):
    project = member_project("Old switch")
    request = make_request(project, workflow="feature")
    run_id, first, second = (uuid4().hex for _ in range(3))
    since = datetime.now(UTC) - timedelta(minutes=1)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(extra_attempts=1))
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=run_id,
                stage_id=REGISTRY.workflows["feature"].planning[0],
                scope="request",
                revision=1,
                status="failed",
            )
        )
        for generation, attempt_id, cli in ((1, first, "claude"), (2, second, "codex")):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    id=attempt_id,
                    stage_run_id=run_id,
                    generation=generation,
                    policy_epoch=0,
                    cli=cli,
                    error_kind="quota",
                )
            )
        conn.execute(
            insert(t.retry_grant).values(
                project_id=project,
                request_id=request,
                id=uuid4().hex,
                stage_run_id=run_id,
                logical_job=run_id,
                cause="cli_switch",
                ordinal=1,
            )
        )
        for seq, kind, payload in (
            (
                1,
                "stage.cli_switched",
                {"requestId": request, "runId": run_id, "from": "claude", "to": "codex"},
            ),
            (2, "stage.failed", {"requestId": request, "attemptId": second, "switchRefused": "quota"}),
        ):
            conn.execute(
                insert(t.event).values(
                    project_id=project,
                    stream_seq=seq,
                    schema_version="1",
                    type=kind,
                    payload=payload,
                    created_at=since,
                )
            )
    prefix = f"/api/v1/projects/{project}"
    listing = client.get(f"{prefix}/requests/{request}")
    detail = client.get(f"{prefix}/stage-runs/{run_id}")
    portfolio = client.get("/api/v1/portfolio", params={"since": (since - timedelta(seconds=1)).isoformat()})
    assert listing.status_code == detail.status_code == portfolio.status_code == 200
    for body in (listing.json(), detail.json()):
        attempts = sorted(
            (a for a in body["attempts"] if a["data"]["stage_run_id"] == run_id),
            key=lambda a: a["data"]["generation"],
        )
        assert [a["data"]["cli"] for a in attempts] == ["claude", "codex"]
        assert attempts[1]["switchRefused"] == "quota"
    entries = {entry["code"]: entry for entry in portfolio.json()["digest"]["entries"]}
    assert entries["cli_switches"]["count"] == 1
    with engine.begin() as conn:
        stored = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run_id)).all()
        assert len(stored) == 2 and all(a.account_id is None for a in stored)
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        maximum = REGISTRY.workflows[row.workflow].max_extra_attempts_per_request
        for index in range(maximum - 1):
            grant = authorize_extra_attempt(
                conn, row, run_id, "quota", registry=REGISTRY, event_key=f"quota-{index}"
            )
            assert isinstance(grant, Grant)
            conn.execute(
                update(t.retry_grant).where(t.retry_grant.c.id == grant.id).values(stage_run_id=run_id)
            )
        assert conn.scalar(select(t.request.c.extra_attempts).where(t.request.c.id == request)) == maximum
        assert authorize_extra_attempt(
            conn, row, run_id, "quota", registry=REGISTRY, event_key="over-limit"
        ) == Refused(reason="retry_limit")
