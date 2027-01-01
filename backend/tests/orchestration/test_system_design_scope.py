"""Kiểm scope qua worker, giao dịch chốt intake và khôi phục sau sự cố."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import (
    DesignComponent,
    DesignDecision,
    DesignField,
    DesignReview,
    DesignTable,
    Plan,
    SystemDesign,
    digest_of,
    parse_artifact,
)
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration import commit, execute
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.schedule import schedule_next
from tests.orchestration.conftest import REGISTRY


class WorkerKilled(BaseException):
    pass


class Agent(FakeAdapter):
    def __init__(self, *, data=False):
        super().__init__(REGISTRY)
        self.data = data

    def run(self, stage_input, output_dir, stop):
        try:
            return self._run(stage_input, output_dir, stop)
        except Exception as error:
            raise WorkerKilled(f"agent run: {type(error).__name__}: {error}") from error

    def _run(self, stage_input, output_dir, stop):
        if stage_input.stage_id == "system_design":
            assert stage_input.design_scope is not None
            pair = (stage_input.stage_id, stage_input.task_key)
            self.calls[pair] = self.calls.get(pair, 0) + 1
            design = SystemDesign(
                scope=stage_input.design_scope,
                designer=stage_input.cli or "claude",
                stack=(),
                components=(
                    DesignComponent(
                        id="request-boundary", name="Request boundary", responsibility="Validate requests."
                    ),
                ),
                connections=(),
                data=(
                    DesignTable(
                        id="preferences",
                        name="Preferences",
                        fields=(
                            DesignField(
                                id="preferences-owner-id",
                                name="owner_id",
                                type="UUID",
                                key=True,
                            ),
                            DesignField(
                                id="preferences-value",
                                name="value",
                                type="JSON",
                                key=False,
                            ),
                        ),
                        relations=(),
                    ),
                ),
                api=(),
                layout=(),
                decisions=(
                    DesignDecision(
                        id="request-path",
                        choice="Keep the API boundary",
                        alternatives="Inline",
                        reason="Preserve separation.",
                    ),
                ),
                assumptions=(),
                change_reason="Existing repository stack is intentionally unchanged.",
            )
            (output_dir / "system_design.json").write_text(design.model_dump_json())
            return StageResult(
                receipts=(
                    UsageRecord(
                        provider="simulated",
                        adapter_namespace="fake",
                        adapter_call_key=stage_input.attempt_id,
                        input_total=100,
                        output_total=16,
                    ),
                )
            )
        result = super().run(stage_input, output_dir, stop)
        if stage_input.stage_id == "intake" and stage_input.design_choice is not None:
            (output_dir / "intake_facts.json").write_bytes(
                canonical_json(
                    {
                        "changes_data": self.data,
                        "changes_api": False,
                        "large": False,
                        "reason": "Data change" if self.data else "Text change",
                    }
                )
            )
        return result


@pytest.fixture
def worker_case(engine, make_project, make_request, bind_repository, tmp_path, monkeypatch):
    original_claim = execute.claim

    def claim_with_fake_cli(conn, *args, **kwargs):
        lease = original_claim(conn, *args, **kwargs)
        if isinstance(lease, Lease):
            conn.execute(update(t.attempt).where(t.attempt.c.id == lease.attempt_id).values(cli="claude"))
            assert conn.scalar(select(t.attempt.c.cli).where(t.attempt.c.id == lease.attempt_id)) == "claude"
        return lease

    monkeypatch.setattr(execute, "claim", claim_with_fake_cli)
    root = Path(__file__).resolve().parents[3]
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    project = make_project("scope-worker")
    bind_repository(project, clone_path=str(root), remote_sha=base)
    request_id = make_request(project, base_sha=base, design_choice="auto")
    store = BlobStore(tmp_path)

    def run(run_id, agent):
        return execute.run_stage(
            engine, store, agent, REGISTRY, EnginePolicy(), project, run_id, "scope-worker"
        )

    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (context,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert run(context, FakeAdapter(REGISTRY)) == "accepted"
    with engine.connect() as conn:
        intake = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "intake"
            )
        ).one()
    return request_id, intake, run


@pytest.mark.parametrize("data", [False, True])
def test_worker_stores_scope_before_scheduling(engine, worker_case, data, monkeypatch):
    request_id, intake, run = worker_case
    # Nhánh remote đổi không thay cây base đã ghim của yêu cầu.
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == intake.project_id)
            .values(remote_sha="0" * 40)
        )
    agent = Agent(data=data)
    original = execute.accept

    def check_accept(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except Exception as error:
            raise WorkerKilled(f"{type(error).__name__}: {error}") from error

    monkeypatch.setattr(execute, "accept", check_accept)
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stages = conn.execute(
            select(t.stage_run)
            .where(t.stage_run.c.request_id == request_id)
            .order_by(t.stage_run.c.step_index)
        ).all()
    assert row.design_scope == ("delta" if data else "none")
    assert row.intake_facts["changes_data"] is data
    design = next(s for s in stages if s.stage_id == "system_design")
    assert design.step_index == intake.step_index + 1
    if data:
        assert design.status == "queued" and design.reason is None
        assert run(design.id, agent) == "accepted"
        assert agent.calls[("system_design", None)] == 1
    else:
        assert design.status == "skipped"
        assert design.reason == "condition false: request.needs_system_design"
        assert ("system_design", None) not in agent.calls
    with engine.connect() as conn:
        review = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design_review"
            )
        ).one()
        plan = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "plan"
            )
        ).one()
    with engine.connect() as conn:
        review = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design_review"
            )
        ).one()
    assert (review.status, review.reason, review.step_index) == (
        "skipped",
        "condition false: request.needs_design_review",
        design.step_index + 1,
    )
    assert plan.status == "queued" and plan.step_index == review.step_index + 1


@pytest.mark.parametrize("data", [False, True])
def test_worker_restart_after_intake_commit(engine, worker_case, monkeypatch, data):
    request_id, intake, run = worker_case
    original = execute.accept

    def die_after_commit(conn, *args, **kwargs):
        original(conn, *args, **kwargs)
        conn.commit()
        raise WorkerKilled()

    with monkeypatch.context() as patch:
        patch.setattr(execute, "accept", die_after_commit)
        with pytest.raises(WorkerKilled):
            run(intake.id, Agent(data=data))
    fresh_agent = Agent(data=not data)
    assert run(intake.id, fresh_agent) == "done"
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        assert row.design_scope == ("delta" if data else "none")
        assert row.intake_facts["changes_data"] is data
        schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        stages = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request_id)).all()
    assert len([s for s in stages if s.stage_id == "intake"]) == 1
    next_stage = next(s for s in stages if s.status == "queued")
    assert next_stage.stage_id == ("system_design" if data else "plan")
    assert next_stage.step_index == intake.step_index + (1 if data else 3)
    assert run(next_stage.id, fresh_agent) == "accepted"
    assert ("intake", None) not in fresh_agent.calls
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert row.design_scope == ("delta" if data else "none")
    assert row.intake_facts["changes_data"] is data


@pytest.mark.parametrize("data", [False, True])
def test_worker_reentered_intake_redecides_scope(engine, worker_case, data):
    request_id, intake, run = worker_case
    assert run(intake.id, Agent(data=not data)) == "accepted"
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        pending = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.status == "queued"
            )
        ).all()
        for stage in pending:
            commit._move(conn, t.stage_run, stage, "cancel")
        commit._supersede_from(conn, row, intake.step_index)
        conn.execute(update(t.request).where(t.request.c.id == request_id).values(cursor=intake.step_index))
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        (next_intake,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert next_intake != intake.id
    assert run(next_intake, Agent(data=data)) == "accepted"
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert row.design_scope == ("delta" if data else "none")
    assert row.intake_facts["changes_data"] is data


def test_worker_legacy_request_keeps_old_stage_positions(engine, worker_case):
    from alembic import command

    from aegisflow.db.migrate import alembic_config, migrate

    request_id, intake, run = worker_case
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request_id).values(design_choice=None))
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        migrate(conn)
    agent = Agent()
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stages = conn.execute(
            select(t.stage_run)
            .where(t.stage_run.c.request_id == request_id)
            .order_by(t.stage_run.c.step_index)
        ).all()
    assert row.design_scope is None and row.intake_facts is None
    assert [stage.stage_id for stage in stages] == ["context_pack", "intake", "plan"]
    assert [stage.step_index for stage in stages] == [0, 1, 2]
    assert stages[-1].status == "queued"
    assert ("system_design", None) not in agent.calls
    assert run(stages[-1].id, agent) == "accepted"
    with engine.connect() as conn:
        stages = conn.execute(
            select(t.stage_run)
            .where(t.stage_run.c.request_id == request_id)
            .order_by(t.stage_run.c.step_index)
        ).all()
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert [stage.stage_id for stage in stages] == ["context_pack", "intake", "plan", "gate_plan"]
    assert [stage.step_index for stage in stages] == [0, 1, 2, 3]
    assert row.status == "waiting_approval"


@pytest.mark.parametrize("point", ["insert_prepared", "request_scope", "schedule_next", "_checkpoint"])
def test_worker_intake_acceptance_rolls_back(engine, worker_case, monkeypatch, point):
    request_id, intake, run = worker_case
    seen = []
    target = "change" if point == "request_scope" else point
    original = getattr(commit, target)
    before = []
    accept = execute.accept

    def snapshot(conn):
        return tuple(
            tuple(conn.execute(select(table).order_by(*table.primary_key.columns)).all())
            for table in (t.request, t.stage_run, t.attempt, t.artifact, t.system_record, t.event, t.outbox)
        )

    def capture(conn, *args, **kwargs):
        before.append(snapshot(conn))
        return accept(conn, *args, **kwargs)

    def die_between_writes(*args, **kwargs):
        result = original(*args, **kwargs)
        if point != "request_scope" or (args[1] is t.request and "design_scope" in kwargs):
            seen.append(True)
            raise WorkerKilled()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(commit, target, die_between_writes)
        patch.setattr(execute, "accept", capture)
        with pytest.raises(WorkerKilled):
            run(intake.id, Agent(data=True))
    assert seen
    with engine.connect() as conn:
        assert snapshot(conn) == before[0]
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stored_run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == intake.id)).one()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == intake.id)).one()
        assert row.design_scope is None and row.intake_facts is None
        assert row.cursor == intake.step_index
        assert stored_run.status == "running"
        assert attempt.ended_at is None and attempt.checkpoint_id is None
        assert not conn.execute(select(t.artifact.c.id).where(t.artifact.c.stage_run_id == intake.id)).all()
        assert not conn.execute(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.step_index > intake.step_index
            )
        ).all()


def test_worker_unreadable_base_blocks_before_agent(engine, worker_case):
    request_id, intake, run = worker_case
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request_id).values(base_sha="0" * 40))
    agent = Agent()
    assert run(intake.id, agent) == "failed"
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert row.status == "blocked" and row.blocked_reason == "repository_base_unreadable"
    assert row.design_scope is None and row.intake_facts is None
    assert agent.calls == {}


def test_worker_base_becomes_unreadable_before_accept(engine, worker_case):
    request_id, intake, run = worker_case

    class LostClone(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            with engine.begin() as conn:
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.project_id == stage_input.project_id)
                    .values(clone_path=None)
                )
            return result

    assert run(intake.id, LostClone()) == "failed"
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == intake.id)).one()
        assert row.status == "blocked" and row.blocked_reason == "repository_base_unreadable"
        assert row.design_scope is None and row.intake_facts is None
        assert stage.status != "succeeded"
        assert not conn.execute(select(t.artifact.c.id).where(t.artifact.c.stage_run_id == intake.id)).all()


def _fixture_commit(root, with_code, code_names=None):
    import hashlib
    import zlib

    git = root / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "config").write_text("[core]\nrepositoryformatversion = 0\nbare = false\n")

    def obj(kind, data):
        raw = f"{kind} {len(data)}\0".encode() + data
        digest = hashlib.sha1(raw).hexdigest()
        folder = git / "objects" / digest[:2]
        folder.mkdir(exist_ok=True)
        (folder / digest[2:]).write_bytes(zlib.compress(raw))
        return bytes.fromhex(digest)

    names = ["README.md", "vite.config.ts"] + (
        list(code_names) if code_names is not None else (["app.py"] if with_code else [])
    )
    entries = b"".join(
        b"100644 " + name.encode() + b"\0" + obj("blob", b"fixture\n") for name in sorted(names)
    )
    tree = obj("tree", entries).hex()
    commit = obj(
        "commit",
        (
            f"tree {tree}\nauthor Test <test@invalid> 1 +0000\n"
            "committer Test <test@invalid> 1 +0000\n\nfixture\n"
        ).encode(),
    ).hex()
    (git / "refs" / "heads" / "main").write_text(commit + "\n")
    return commit


@pytest.mark.parametrize("filename", ["index.html", "styles.css"])
def test_html_and_css_are_code(tmp_path, filename):
    from aegisflow.orchestration.design_scope import has_code

    repo = tmp_path / filename
    repo.mkdir()
    commit = _fixture_commit(repo, False, [filename])
    assert has_code(repo, commit)


def test_scope_probe_accepts_syncing_binding(engine, worker_case):
    from aegisflow.orchestration.design_scope import pinned_has_code

    request_id, _, _ = worker_case
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(
                t.repository_binding.c.project_id
                == conn.scalar(select(t.request.c.project_id).where(t.request.c.id == request_id))
            )
            .values(status="syncing")
        )
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert pinned_has_code(conn, request, Path(__file__).resolve().parents[3]) is True


def test_pre_e2_agent_snapshot_keeps_intake_without_new_facts(tmp_path):
    import io
    import tarfile

    from aegisflow.orchestration.registry import (
        RequestFlags,
        has_system_design,
        load_registry,
        workflow_outputs,
    )

    root = Path(__file__).resolve().parents[3]
    archive = subprocess.check_output(["git", "archive", "d63eedae"], cwd=root)
    snapshot = tmp_path / "pre-e2"
    snapshot.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(snapshot, filter="data")
    old = load_registry(snapshot)
    assert "scaffold-design" not in old.workflows
    assert not has_system_design(old, "feature", "auto")
    stages = old.resolve(
        "feature",
        RequestFlags(
            touches_ui=False, touches_backend=True, has_approved_baseline=False, design_choice="auto"
        ),
    )
    assert "system_design" not in tuple(stage.stage_id for stage in stages)
    assert "intake_facts" not in {item.name for item in workflow_outputs(old.stages["intake"], "feature")}


def test_fake_adapter_always_design_on_empty_repository_reaches_plan_gate(
    engine, make_project, make_request, bind_repository, tmp_path
):
    repo = tmp_path / "simulated-empty"
    repo.mkdir()
    base = _fixture_commit(repo, False)
    project = make_project("simulated-design")
    bind_repository(project, clone_path=str(repo), remote_sha=base)
    request_id = make_request(project, base_sha=base, design_choice="always")
    store = BlobStore(tmp_path / "artifacts")
    adapter = FakeAdapter(REGISTRY)

    def next_run(stage_id):
        with engine.connect() as conn:
            return conn.execute(
                select(t.stage_run).where(
                    t.stage_run.c.request_id == request_id,
                    t.stage_run.c.stage_id == stage_id,
                    t.stage_run.c.status == "queued",
                )
            ).one()

    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (context,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert (
        execute.run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, context, "sim")
        == "accepted"
    )
    intake = next_run("intake")
    assert (
        execute.run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, intake.id, "sim")
        == "accepted"
    )
    design = next_run("system_design")
    result = execute.run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, design.id, "sim")
    if result != "accepted":
        with engine.connect() as conn:
            failures = conn.execute(
                select(t.event.c.payload).where(
                    t.event.c.project_id == project, t.event.c.type == "stage.failed"
                )
            ).all()
        pytest.fail(f"fake system design failed: {failures}")
    review = next_run("system_design_review")
    assert (
        execute.run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, review.id, "sim")
        == "accepted"
    )
    plan = next_run("plan")
    assert (
        execute.run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, plan.id, "sim")
        == "accepted"
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stages = conn.execute(
            select(t.stage_run.c.stage_id, t.stage_run.c.status)
            .where(t.stage_run.c.request_id == request_id)
            .order_by(t.stage_run.c.step_index)
        ).all()
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.request_id == request_id)).all()
        gate = conn.execute(
            select(t.gate).where(t.gate.c.request_id == request_id, t.gate.c.kind == "plan")
        ).one()
    assert row.design_scope == "full" and row.status == "waiting_approval"
    assert row.design_review_state == "reviewed"
    assert stages[-1] == ("gate_plan", "waiting_approval")
    design_ref = next(item for item in artifacts if item.kind == "system_design")
    review_ref = next(item for item in artifacts if item.kind == "system_design_review")
    assert gate.design_bundle["system_design"] == design_ref.sha256
    assert gate.design_bundle["system_design_review"] == review_ref.sha256
    plan_ref = next(item for item in artifacts if item.kind == "plan")
    with store.open(design_ref.blob_sha256) as handle:
        design_value = parse_artifact("system_design", handle.read())
    with store.open(plan_ref.blob_sha256) as handle:
        plan_value = Plan.model_validate(parse_artifact("plan", handle.read()).model_dump())
    assert isinstance(design_value, SystemDesign)
    review_ref = next(item for item in artifacts if item.kind == "system_design_review")
    with store.open(review_ref.blob_sha256) as handle:
        review_value = DesignReview.model_validate(parse_artifact("system_design_review", handle.read()))
    assert review_value.design_digest == digest_of(design_value)
    assert review_value.same_cli is True
    assert plan_value.design_digest == digest_of(design_value)
    assert plan_value.tasks[0].design_refs == ("simulated-choice",)


@pytest.mark.parametrize(
    ("workflow", "choice", "with_code", "reason"),
    [
        ("feature", "skip", False, "design_skip_requires_code"),
        ("bugfix", "auto", False, "empty_repository_use_feature"),
        ("small-change", "auto", False, "empty_repository_use_feature"),
        ("bugfix", None, False, None),
        ("small-change", None, False, None),
        ("feature", "skip", True, None),
        ("scaffold", None, False, None),
    ],
)
def test_worker_checks_empty_repository_before_model_claim(
    engine, make_project, make_request, bind_repository, tmp_path, workflow, choice, with_code, reason
):
    repo = tmp_path / "repo"
    repo.mkdir()
    base = _fixture_commit(repo, with_code)
    project = make_project("preflight")
    bind_repository(project, clone_path=str(repo), remote_sha=base)
    request_id = make_request(project, workflow=workflow, design_choice=choice, base_sha=base)
    store = BlobStore(tmp_path / "artifacts")
    agent = FakeAdapter(REGISTRY)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (run_id,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert (
        execute.run_stage(engine, store, agent, REGISTRY, EnginePolicy(), project, run_id, "worker")
        == "accepted"
    )
    with engine.connect() as conn:
        run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.status == "queued"
            )
        ).one()
    result = execute.run_stage(engine, store, agent, REGISTRY, EnginePolicy(), project, run.id, "worker")
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        attempts = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).all()
        reservations = conn.execute(
            select(t.reservation).where(t.reservation.c.request_id == request_id)
        ).all()
    if reason:
        assert result == reason
        assert row.status == "blocked" and row.blocked_reason == reason
        assert attempts == [] and reservations == []
        assert (run.stage_id, None) not in agent.calls
    else:
        assert result == "accepted"
        assert row.status != "blocked"


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("scope", "full", "design_scope_mismatch"),
        ("designer", None, "design_designer_mismatch"),
    ],
)
def test_commit_rejects_system_design_worker_fact_mismatch(engine, worker_case, field, value, code):
    request_id, intake, run = worker_case

    class MismatchedDesignAgent(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "system_design":
                path = output_dir / "system_design.json"
                replacement = value
                if field == "designer":
                    replacement = "codex" if stage_input.cli != "codex" else "claude"
                design = SystemDesign.model_validate_json(path.read_bytes()).model_copy(
                    update={field: replacement}
                )
                path.write_text(design.model_dump_json())
            return result

    agent = MismatchedDesignAgent(data=True)
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        design_run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design"
            )
        ).one()
    assert run(design_run.id, agent) == "failed"
    with engine.connect() as conn:
        events = conn.scalars(
            select(t.event.c.payload).where(
                t.event.c.type == "stage.failed", t.event.c.payload["requestId"].astext == request_id
            )
        ).all()
    assert events[-1]["cause"]["code"] == code


@pytest.mark.parametrize("duplicate", [False, True])
def test_worker_rejects_decision_file_without_exactly_one_writer(engine, worker_case, duplicate):
    request_id, intake, run = worker_case

    class DecisionFileAgent(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "plan":
                path = output_dir / "plan.json"
                value = Plan.model_validate_json(path.read_bytes())
                first = value.tasks[0].model_copy(
                    update={
                        "design_refs": ("preferences", "request-path"),
                        "allowed_files": ("docs/architecture/decision.md",) if duplicate else ("src/app.py",),
                    }
                )
                tasks = (first,)
                if duplicate:
                    tasks += (first.model_copy(update={"key": "TASK-2", "design_refs": ()}),)
                value = value.model_copy(update={"tasks": tasks})
                value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
                path.write_text(value.model_dump_json())
            return result

    agent = DecisionFileAgent(data=True)
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        design_run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design"
            )
        ).one()
    assert run(design_run.id, agent) == "accepted"
    with engine.connect() as conn:
        plan_run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "plan"
            )
        ).one()
    assert run(plan_run.id, agent) == "failed"
    with engine.connect() as conn:
        event = conn.scalars(
            select(t.event.c.payload)
            .where(t.event.c.type == "stage.failed", t.event.c.payload["requestId"].astext == request_id)
            .order_by(t.event.c.stream_seq.desc())
        ).first()
        assert event["cause"]["code"] == ("plan_decision_file_owner" if duplicate else "plan_decision_file")
        assert conn.scalar(select(t.plan.c.version).where(t.plan.c.request_id == request_id)) is None


@pytest.mark.parametrize("missing", [False, True])
def test_worker_plan_binds_accepted_design(engine, worker_case, missing):
    from aegisflow.contracts.artifacts import DesignDecision, Plan, digest_of

    request_id, intake, run = worker_case

    class DesignAgent(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "system_design":
                path = output_dir / "system_design.json"
                design = SystemDesign.model_validate_json(path.read_bytes()).model_copy(
                    update={
                        "decisions": (
                            DesignDecision(
                                id="dec-1",
                                choice=f"Choice {self.calls[('system_design', None)]}",
                                alternatives="Direct",
                                reason="Isolation",
                            ),
                        )
                    }
                )
                path.write_text(design.model_dump_json())
            if stage_input.stage_id == "plan":
                self.last_error = stage_input.last_error
                design = SystemDesign.model_validate_json(stage_input.artifacts["system_design"].content)
                path = output_dir / "plan.json"
                plan = Plan.model_validate_json(path.read_bytes())
                refs = ("preferences", "preferences-owner-id", "preferences-value") + (
                    () if missing and self.calls[("plan", None)] == 1 else ("dec-1",)
                )
                task = plan.tasks[0].model_copy(update={"design_refs": refs})
                plan = plan.model_copy(update={"tasks": (task,), "design_digest": digest_of(design)})
                plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
                path.write_text(plan.model_dump_json())
            return result

    agent = DesignAgent(data=True)
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        design_run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design"
            )
        ).one()
    design_result = run(design_run.id, agent)
    if design_result != "accepted":
        with engine.connect() as conn:
            events = conn.scalars(
                select(t.event.c.payload).where(
                    t.event.c.type == "stage.failed", t.event.c.payload["requestId"].astext == request_id
                )
            ).all()
        pytest.fail(f"design stage failed with {events[-1].get('cause') if events else None}")
    with engine.connect() as conn:
        plan_run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "plan"
            )
        ).one()
    if missing:
        assert run(plan_run.id, agent) == "failed"
        with engine.connect() as conn:
            events = conn.scalars(
                select(t.event.c.payload).where(
                    t.event.c.type == "stage.failed", t.event.c.payload["requestId"].astext == request_id
                )
            ).all()
            assert events[-1]["cause"]["code"] == "plan_design_coverage"
            assert conn.scalar(select(t.plan.c.version).where(t.plan.c.request_id == request_id)) is None
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == plan_run.id).values(not_before=None))
        assert run(plan_run.id, agent) == "accepted"
        assert agent.last_error.code == "plan_design_coverage"
        assert agent.last_error.items == ("dec-1",)
        return
    result = run(plan_run.id, agent)
    if result != "accepted":
        with engine.connect() as conn:
            events = conn.scalars(
                select(t.event.c.payload).where(
                    t.event.c.type == "stage.failed", t.event.c.payload["requestId"].astext == request_id
                )
            ).all()
        pytest.fail(f"plan stage failed with {events[-1].get('cause') if events else None}")
    with engine.connect() as conn:
        design = SystemDesign.model_validate(
            conn.execute(
                select(t.artifact.c.content).where(
                    t.artifact.c.stage_run_id == design_run.id, t.artifact.c.kind == "system_design"
                )
            ).scalar_one()
        )
        plan = Plan.model_validate(
            conn.execute(select(t.plan.c.payload).where(t.plan.c.request_id == request_id)).scalar_one()
        )
    assert plan.design_digest == digest_of(design)
    assert plan.tasks[0].design_refs == (
        "preferences",
        "preferences-owner-id",
        "preferences-value",
        "dec-1",
    )
    from aegisflow.api.decisions import supersede_gates
    from aegisflow.contracts.entities import GateKind

    # Mô phỏng đích quay về thiết kế của E5 bằng các thao tác định tuyến hiện có.
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        supersede_gates(conn, row, (GateKind.PLAN,), None, datetime.now(UTC))
        commit._supersede_from(conn, row, design_run.step_index)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == request_id)
            .values(cursor=design_run.step_index, status="planning")
        )
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        (next_design,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert run(next_design, agent) == "accepted"
    with engine.connect() as conn:
        next_plan = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id,
                t.stage_run.c.stage_id == "plan",
                t.stage_run.c.status == "queued",
            )
        ).one()
        assert (
            conn.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == plan_run.id)) == "superseded"
        )
    assert run(next_plan.id, agent) == "accepted"
    with engine.connect() as conn:
        newer = Plan.model_validate(
            conn.scalar(
                select(t.plan.c.payload).where(t.plan.c.request_id == request_id, t.plan.c.version == 2)
            )
        )
    assert newer.design_digest != plan.design_digest


@pytest.mark.parametrize("invalid", ["section", "same_cli"])
def test_commit_rejects_invalid_design_review(engine, worker_case, invalid):
    import json

    request_id, intake, run = worker_case

    class InvalidReviewAgent(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "intake":
                path = output_dir / "intake_facts.json"
                facts = json.loads(path.read_text())
                facts["large"] = True
                path.write_text(json.dumps(facts))
            elif stage_input.stage_id == "system_design_review":
                path = output_dir / "system_design_review.json"
                review = json.loads(path.read_text())
                if invalid == "same_cli":
                    review["same_cli"] = not review["same_cli"]
                else:
                    review["findings"] = [
                        {
                            "id": "bad-reference",
                            "level": "consider",
                            "section": "missing-section",
                            "reason": "The section is missing.",
                            "suggestion": "Use a valid section.",
                        }
                    ]
                path.write_text(json.dumps(review))
            return result

    agent = InvalidReviewAgent(data=True)
    assert run(intake.id, agent) == "accepted"
    with engine.connect() as conn:
        design = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design"
            )
        ).one()
    assert run(design.id, agent) == "accepted"
    with engine.connect() as conn:
        review = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "system_design_review"
            )
        ).one()
    assert run(review.id, agent) == "failed"
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.artifact.c.id).where(
                    t.artifact.c.request_id == request_id, t.artifact.c.kind == "system_design_review"
                )
            )
            is None
        )


def test_restart_after_review_accept_keeps_one_repair(engine, worker_case, monkeypatch):
    import json

    request_id, intake, run = worker_case

    class RepairAgent(Agent):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "intake":
                path = output_dir / "intake_facts.json"
                facts = json.loads(path.read_text())
                facts["large"] = True
                path.write_text(json.dumps(facts))
            elif stage_input.stage_id == "system_design_review":
                path = output_dir / "system_design_review.json"
                review = json.loads(path.read_text())
                review["findings"] = [
                    {
                        "id": "repair",
                        "level": "must_fix",
                        "section": "request-path",
                        "reason": "The design needs a correction.",
                        "suggestion": "Correct the decision.",
                    }
                ]
                path.write_text(json.dumps(review))
            return result

    def stage(stage_id):
        with engine.connect() as conn:
            return conn.execute(
                select(t.stage_run).where(
                    t.stage_run.c.request_id == request_id,
                    t.stage_run.c.stage_id == stage_id,
                    t.stage_run.c.status == "queued",
                )
            ).one()

    agent = RepairAgent(data=True)
    assert run(intake.id, agent) == "accepted"
    assert run(stage("system_design").id, agent) == "accepted"
    review = stage("system_design_review")
    original = execute.accept

    def die_after_commit(conn, *args, **kwargs):
        original(conn, *args, **kwargs)
        conn.commit()
        raise WorkerKilled()

    with monkeypatch.context() as patch:
        patch.setattr(execute, "accept", die_after_commit)
        with pytest.raises(WorkerKilled):
            run(review.id, agent)
    assert run(review.id, RepairAgent(data=True)) == "done"
    repair = stage("system_design")
    with engine.connect() as conn:
        reviews = conn.execute(
            select(t.artifact.c.id).where(
                t.artifact.c.request_id == request_id, t.artifact.c.kind == "system_design_review"
            )
        ).all()
        queued = conn.execute(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == request_id,
                t.stage_run.c.stage_id == "system_design",
                t.stage_run.c.status == "queued",
            )
        ).all()
    assert len(reviews) == 1
    assert queued == [(repair.id,)]
