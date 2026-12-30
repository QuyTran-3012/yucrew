"""Diff dở của lượt bị ngắt: giữ riêng, đọc được sau khi đổi tài khoản và không bao giờ thành kết quả."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import MAX_ARTIFACT_BYTES, UNFINISHED_DIFF
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.fake_plan_content import _acceptance
from aegisflow.orchestration import commit, execute
from aegisflow.orchestration.execute import run_stage
from aegisflow.runtime.refusal import Refusal
from tests.api.conftest import artifact_row
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_claim_route import account, policy, profile

POLICY = policy()


def account_case(db, run_seed, task_run_seed, **seed):
    project, request, run = run_seed(**seed)
    stage = next(s for s in REGISTRY.workflows["feature"].planning if REGISTRY.stages[s].role == "planner")
    db.execute(
        update(t.stage_run)
        .where(t.stage_run.c.id == run)
        .values(stage_id=stage, step_index=REGISTRY.workflows["feature"].planning.index(stage))
    )
    db.execute(update(t.request).where(t.request.c.id == request).values(base_sha="a" * 40))
    db.commit()
    profile(db.engine, "claude")
    with db.engine.begin() as conn:
        account(conn, position=1)
        account(conn, position=2)
    return project, request, run


def close_runtime(engine, data):
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=data.project_id,
                attempt_id=data.attempt_id,
                profile_id="claude-linux",
                account_id=data.route.account_id,
                account_epoch=data.route.account_epoch,
                container_name=data.attempt_id,
                extinction="confirmed",
                closed_at=datetime.now(UTC),
            )
        )


PATCH = b"diff --git a/half.txt b/half.txt\n+half\n"


class Interrupted:
    """Lượt đầu bị ngắt sau khi đã sửa; lượt sau chạy tới cùng."""

    def __init__(self, engine, *, patch=PATCH, kind=ErrorKind.QUOTA, during=None):
        self.engine, self.patch, self.kind, self.during = engine, patch, kind, during
        self.fake, self.seen = FakeAdapter(REGISTRY), []

    def run(self, stage_input, output_dir, stop):
        self.seen.append(stage_input)
        if stage_input.generation > 1:
            return self.fake.run(stage_input, output_dir, stop)
        close_runtime(self.engine, stage_input)
        if self.during is not None:
            self.during(stage_input)
        return StageResult(
            error_kind=self.kind,
            refusal=Refusal(kind="quota", source="claude_rate_limit")
            if self.kind == ErrorKind.QUOTA
            else None,
            model_called=False,
            unfinished=self.patch,
        )


def go(engine, store, adapter, project, run):
    with engine.begin() as conn:
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()
        exists = conn.scalar(
            select(t.artifact.c.id).where(
                t.artifact.c.request_id == stage.request_id, t.artifact.c.kind == "acceptance"
            )
        )
    if exists is None:
        data = canonical_json(_acceptance().model_dump(mode="json"))
        store.write(data)
        digest = hashlib.sha256(data).hexdigest()
        source, attempt = uuid.uuid4().hex, uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=stage.request_id,
                    id=source,
                    stage_id=REGISTRY.workflows["feature"].planning[0],
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=stage.request_id,
                    stage_run_id=source,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                )
            )
            conn.execute(
                insert(t.artifact).values(
                    **artifact_row(
                        project,
                        stage.request_id,
                        source,
                        attempt,
                        "acceptance",
                        content=_acceptance().model_dump(mode="json"),
                        sha256=digest,
                        blob_sha256=digest,
                        size_bytes=len(data),
                    )
                )
            )
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(not_before=None))
    return run_stage(engine, store, adapter, REGISTRY, POLICY, project, run, "worker")


def kept(engine, request):
    with engine.connect() as conn:
        return conn.execute(
            select(t.artifact).where(t.artifact.c.request_id == request, t.artifact.c.kind == UNFINISHED_DIFF)
        ).all()


def attempts(engine, run):
    with engine.connect() as conn:
        return conn.execute(
            select(t.attempt).where(t.attempt.c.stage_run_id == run).order_by(t.attempt.c.generation)
        ).all()


def test_unfinished_diff_stays_readable_after_account_change(
    db, engine, run_seed, task_run_seed, member_project, client, signed_in, settings
):
    project, request, run = account_case(
        db, run_seed, task_run_seed, project=member_project("Unfinished diff")
    )
    store, adapter = BlobStore(settings.data_dir), Interrupted(engine)
    assert go(engine, store, adapter, project, run) == "failed"
    outcome = go(engine, store, adapter, project, run)
    first, second = adapter.seen
    assert first.previous_plan is None
    assert second.last_error is None
    assert first.cli == second.cli == "claude"
    assert first.route.account_id != second.route.account_id
    assert second.feedback[UNFINISHED_DIFF].content == PATCH
    assert outcome == "accepted"
    assert second.artifacts == first.artifacts
    assert {k: v for k, v in second.feedback.items() if k != UNFINISHED_DIFF} == first.feedback
    old, new = attempts(engine, run)
    (row,) = kept(engine, request)
    assert (row.attempt_id, row.stage_run_id, row.content, row.head_sha) == (old.id, run, None, None)
    assert old.output_artifact_ids == []
    assert row.id in new.input_artifact_ids
    assert row.id not in new.output_artifact_ids

    base = f"/api/v1/projects/{project}"
    response = client.get(f"{base}/requests/{request}/artifacts")
    assert response.status_code == 200, response.text
    listed = response.json()["items"]
    (item,) = [entry for entry in listed if entry["data"]["kind"] == UNFINISHED_DIFF]
    assert (item["data"]["attempt_id"], item["sizeBytes"]) == (old.id, len(PATCH))
    assert client.get(f"{base}/artifacts/{row.id}").content == PATCH
    (view,) = [
        entry
        for entry in client.get(f"{base}/snapshot").json()["artifacts"]
        if entry["data"]["kind"] == UNFINISHED_DIFF
    ]
    assert view["content"] == {"kind": "text", "value": PATCH.decode()}
    other = member_project("Other")
    assert client.get(f"/api/v1/projects/{other}/artifacts/{row.id}").status_code == 404
    assert client.get(f"/api/v1/projects/{other}/requests/{request}/artifacts").status_code == 404


def test_stage_that_runs_out_of_time_keeps_its_diff(
    db, engine, run_seed, task_run_seed, tmp_path, monkeypatch
):
    project, request, run = account_case(db, run_seed, task_run_seed)
    clock = {"extra": 0.0}
    real = execute.monotonic
    monkeypatch.setattr(execute, "monotonic", lambda: real() + clock["extra"])
    adapter = Interrupted(engine, kind=ErrorKind.CRASH, during=lambda _: clock.update(extra=10.0**6))
    assert go(engine, BlobStore(tmp_path), adapter, project, run) == "failed"
    (attempt,) = attempts(engine, run)
    assert attempt.error_kind == "timeout"
    assert [row.attempt_id for row in kept(engine, request)] == [attempt.id]
    with engine.connect() as conn:
        payload = conn.scalar(
            select(t.event.c.payload).where(t.event.c.project_id == project, t.event.c.type == "stage.failed")
        )
    assert payload["cause"] == {"code": "timeout", "items": []}


def test_attempt_that_lost_its_lease_cannot_keep_a_diff(db, engine, run_seed, task_run_seed, tmp_path):
    project, request, run = account_case(db, run_seed, task_run_seed)

    def expire(data):
        with engine.begin() as conn:
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == data.attempt_id)
                .values(lease_expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )

    adapter = Interrupted(engine, during=expire)
    assert go(engine, BlobStore(tmp_path), adapter, project, run) == "rejected"
    assert kept(engine, request) == []


@pytest.mark.parametrize("failure", ["secret", "size", "store", "insert"])
def test_diff_that_cannot_be_kept_never_stops_account_change(
    db, engine, run_seed, task_run_seed, tmp_path, monkeypatch, caplog, failure
):
    project, request, run = account_case(db, run_seed, task_run_seed)
    patch = PATCH
    if failure == "secret":
        patch += b"+ghp_" + b"q" * 36
    elif failure == "size":
        patch += b"x" * MAX_ARTIFACT_BYTES
    elif failure == "store":
        original = BlobStore.write

        def write(self, data):
            if data == PATCH:
                raise OSError("private-detail")
            return original(self, data)

        monkeypatch.setattr(BlobStore, "write", write)
    else:
        insert_prepared = commit.insert_prepared

        def broken(conn, item):
            if item.ref.kind == UNFINISHED_DIFF:
                conn.execute(text("SELECT 1/0"))  # lỗi thật của Postgres giữa giao dịch
            return insert_prepared(conn, item)

        monkeypatch.setattr(commit, "insert_prepared", broken)
    store, adapter = BlobStore(tmp_path), Interrupted(engine, patch=patch)
    assert go(engine, store, adapter, project, run) == "failed"
    assert "unfinished_diff_dropped" in caplog.text and "private-detail" not in caplog.text
    assert kept(engine, request) == []
    assert go(engine, store, adapter, project, run) == "accepted", [
        (a.error_kind, a.cli) for a in attempts(engine, run)
    ]
    assert [row.error_kind for row in attempts(engine, run)] == ["quota", None]
    assert [data.cli for data in adapter.seen] == ["claude", "claude"]
    assert adapter.seen[0].route.account_id != adapter.seen[1].route.account_id


def test_repair_run_reads_the_reports_but_not_the_unfinished_diff(
    db, engine, run_seed, task_run_seed, tmp_path
):
    project, request, run = account_case(db, run_seed, task_run_seed)
    store = BlobStore(tmp_path)
    failed, attempt = uuid.uuid4().hex, uuid.uuid4().hex
    stage = db.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
    db.execute(
        insert(t.stage_run).values(
            project_id=project,
            request_id=request,
            id=failed,
            stage_id=stage,
            scope="request",
            status="failed",
            revision=1,
        )
    )
    db.execute(
        insert(t.attempt).values(
            project_id=project,
            request_id=request,
            stage_run_id=failed,
            id=attempt,
            generation=1,
            policy_epoch=0,
        )
    )
    for kind, data in (("plan_md", b"report"), (UNFINISHED_DIFF, PATCH)):
        store.write(data)
        digest = hashlib.sha256(data).hexdigest()
        row = artifact_row(
            project, request, failed, attempt, kind, content=None, sha256=digest, blob_sha256=digest
        )
        db.execute(insert(t.artifact).values(**row))
    db.execute(
        insert(t.retry_grant).values(
            project_id=project,
            id=uuid.uuid4().hex,
            request_id=request,
            stage_run_id=run,
            logical_job=failed,
            cause="repair",
            ordinal=1,
        )
    )
    from aegisflow.events import append_event

    append_event(
        db,
        project,
        "stage.failed",
        {"attemptId": attempt, "cause": {"code": "empty_patch", "items": []}},
        actor_id=None,
    )
    db.commit()
    adapter = Interrupted(engine)
    assert go(engine, store, adapter, project, run) == "failed"
    assert set(adapter.seen[0].feedback) == {"plan_md"}
    assert adapter.seen[0].last_error.code == "empty_patch"


def test_timeout_retry_receives_unfinished_diff(db, engine, run_seed, task_run_seed, tmp_path):
    project, request, run = account_case(db, run_seed, task_run_seed)
    store, adapter = BlobStore(tmp_path), Interrupted(engine, kind=ErrorKind.TIMEOUT)
    assert go(engine, store, adapter, project, run) == "failed"
    assert go(engine, store, adapter, project, run) == "accepted"
    assert adapter.seen[1].feedback[UNFINISHED_DIFF].content == PATCH
    old, new = attempts(engine, run)
    (row,) = kept(engine, request)
    assert row.attempt_id == old.id
    assert row.id in new.input_artifact_ids
