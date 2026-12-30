"""P0-2: mọi input của cả năm workflow là output worker đã ghi kèm hash trước khi dùng."""

from hashlib import sha256

import pytest
from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from tests.api.test_fake_planning import create_and_drain
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_simulation import simulate_to_pr


class Recording:
    def __init__(self, inner):
        self.inner, self.inputs = inner, []

    def run(self, stage_input, output_dir, stop):
        self.inputs.append(stage_input)
        return self.inner.run(stage_input, output_dir, stop)


@pytest.mark.parametrize(
    ("workflow", "ui"),
    (
        ("small-change", False),
        ("feature", True),
        ("bugfix", True),
        ("refactor", True),
        ("ui-feature", True),
    ),
)
def test_every_input_was_recorded_by_the_worker_with_its_hash(
    client, signed_in, member_project, bind_repository, engine, tmp_path, workflow, ui
):
    adapter = Recording(FakeAdapter(REGISTRY))
    simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, workflow, ui, adapter
    )
    project = adapter.inputs[0].project_id
    store = BlobStore(tmp_path / project)
    with engine.connect() as conn:
        attempts = {a.id: a for a in conn.execute(select(t.attempt).where(t.attempt.c.project_id == project))}
        artifacts = {
            a.id: a for a in conn.execute(select(t.artifact).where(t.artifact.c.project_id == project))
        }
    used = 0
    for data in adapter.inputs:
        consumer = attempts[data.attempt_id]
        given = (*data.artifacts.items(), *data.feedback.items())
        assert set(consumer.input_artifact_ids) == {item.id for _, item in given}
        for name, item in given:
            row = artifacts[item.id]
            producer = attempts[row.attempt_id]
            assert (row.kind, row.request_id) == (name, data.request_id)
            # Lượt sinh ra nó đã kết thúc, được nhận và ghi nó là output trước lượt dùng.
            assert producer.id != consumer.id and producer.ended_at <= consumer.started_at
            assert item.id in producer.output_artifact_ids
            with store.open(row.blob_sha256) as blob:
                assert blob.read() == item.content
            assert row.sha256 == item.sha256 == sha256(item.content).hexdigest()
            used += 1
    assert used


class Tamper:
    """Ngay trước khi verify được dựng input, đổi hash đã ghi của diff."""

    def __init__(self, inner, engine):
        self.inner, self.engine, self.stages = inner, engine, []

    def run(self, stage_input, output_dir, stop):
        self.stages.append(stage_input.stage_id)
        result = self.inner.run(stage_input, output_dir, stop)
        if stage_input.stage_id == REGISTRY.workflows["small-change"].per_task[0]:
            self.pending = stage_input.request_id
        return result


def test_input_that_no_longer_matches_its_recorded_hash_never_reaches_a_stage(
    client, signed_in, member_project, bind_repository, engine, tmp_path, monkeypatch
):
    from aegisflow.orchestration import execute

    project = member_project("tampered-input")
    bind_repository(project)
    store = BlobStore(tmp_path)
    adapter = Tamper(FakeAdapter(REGISTRY), engine)
    workflow = REGISTRY.workflows["small-change"]
    consumer = workflow.per_task[1]
    original = execute.run_stage
    damaged = []

    def run_stage(engine_, store_, adapter_, registry, policy, project_, run_id, worker):
        with engine_.begin() as conn:
            run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
            if run.stage_id == consumer and run.scope == "task" and not damaged:
                damaged.append(True)
                conn.execute(
                    update(t.artifact)
                    .where(t.artifact.c.request_id == run.request_id, t.artifact.c.kind == "diff")
                    .values(sha256="0" * 64)
                )
        return original(engine_, store_, adapter_, registry, policy, project_, run_id, worker)

    monkeypatch.setattr(execute, "run_stage", run_stage)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    run_jobs(engine, store, adapter)
    from tests.orchestration.test_simulation_faults import approve

    approve(client, signed_in, engine, project)
    run_jobs(engine, store, adapter)
    assert damaged and consumer not in adapter.stages
    with engine.connect() as conn:
        errors = conn.scalars(
            select(t.attempt.c.error_kind)
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(t.attempt.c.request_id == request.id, t.stage_run.c.stage_id == consumer)
        ).all()
        status = conn.scalar(select(t.request.c.status).where(t.request.c.id == request.id))
    assert errors == ["artifact_invalid"] and status != "pr_open"
