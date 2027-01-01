import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert

from aegisflow.db import tables as t
from aegisflow.orchestration.registry import RequestFlags, load_registry
from tests.api.conftest import *  # noqa: F403
from tests.api.conftest import artifact_row
from tests.api.conftest import bind_repository as simulated_binding  # noqa: F401
from tests.api.test_schema import scratch  # noqa: F401

REGISTRY = load_registry(Path(__file__).resolve().parents[3])


def plan_design_bundle(conn, project_id, request_id):
    from aegisflow.manager.design_bundle import bundles

    return bundles(conn, ((project_id, request_id),)).get((project_id, request_id), {})


@pytest.fixture
def bind_repository(simulated_binding):  # noqa: F811
    """Worker đọc commit thật; chỉ dùng Git đọc, không cần tạo clone thủ công."""
    root = Path(__file__).resolve().parents[3]
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

    def bind(project_id, **over):
        return simulated_binding(project_id, **({"clone_path": str(root), "remote_sha": base} | over))

    return bind


def expanded_stage(
    role: str,
    *,
    workflow: str = "feature",
    touches_ui: bool = False,
    touches_backend: bool = False,
    has_approved_baseline: bool = False,
    registry=REGISTRY,
) -> tuple[str, int]:
    steps = registry.expand(
        workflow,
        RequestFlags(
            touches_ui=touches_ui,
            touches_backend=touches_backend,
            has_approved_baseline=has_approved_baseline,
        ),
        {},
    )
    for index, step in enumerate(steps):
        if step.task_key is None and registry.stages[step.stage_id].role == role:
            return step.stage_id, index
    raise AssertionError(f"no {role} stage in expanded {workflow} request")


@pytest.fixture
def run_seed(engine, make_project, make_request):
    def seed(*, project=None, request=None, status="running", run_status="queued", policy_epoch=0):
        p = project or make_project("claim")
        r = request or make_request(p, status=status, policy_epoch=policy_epoch)
        run = uuid.uuid4().hex
        stage = REGISTRY.workflows["feature"].planning[0]
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=p,
                    request_id=r,
                    id=run,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status=run_status,
                    reason="test" if run_status == "skipped" else None,
                )
            )
        return p, r, run

    return seed


@pytest.fixture
def task_run_seed(run_seed, owner):
    class Seed:
        def __call__(self, conn):
            p, r, source = run_seed()
            self.p, self.r, self.source = p, r, source
            task, dependency = uuid.uuid4().hex, uuid.uuid4().hex
            for id_, key in ((task, "TARGET"), (dependency, "DEP")):
                conn.execute(
                    insert(t.task).values(
                        project_id=p,
                        request_id=r,
                        id=id_,
                        key=key,
                        title=key,
                        status="queued",
                        revision=1,
                        token_estimate=1,
                    )
                )
            attempt, artifact = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute(
                insert(t.attempt).values(
                    project_id=p, request_id=r, id=attempt, stage_run_id=source, generation=1, policy_epoch=0
                )
            )
            conn.execute(
                insert(t.artifact).values(**artifact_row(p, r, source, attempt, "plan", id=artifact))
            )
            conn.execute(
                insert(t.plan).values(
                    project_id=p,
                    request_id=r,
                    version=1,
                    digest="digest",
                    artifact_id=artifact,
                    payload={
                        "tasks": [dict(key="DEP", depends_on=[]), dict(key="TARGET", depends_on=["DEP"])]
                    },
                )
            )
            stage = REGISTRY.workflows["feature"].per_task[0]
            steps = REGISTRY.expand(
                "feature",
                RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False),
                {"DEP": (), "TARGET": ("DEP",)},
            )
            index = next(i for i, s in enumerate(steps) if s.stage_id == stage and s.task_key == "TARGET")
            run = uuid.uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=p,
                    request_id=r,
                    id=run,
                    task_id=task,
                    stage_id=stage,
                    scope="task",
                    revision=1,
                    status="queued",
                    step_index=index,
                )
            )
            return p, r, run, task, dependency

        def approve(self, conn):
            from sqlalchemy import select

            plan = conn.execute(select(t.plan).where(t.plan.c.request_id == self.r)).one()
            bundle = plan_design_bundle(conn, self.p, self.r) if plan.payload.get("design_digest") else None
            stage = next(
                s for s in REGISTRY.workflows["feature"].planning if REGISTRY.stages[s].kind == "gate"
            )
            gate_run = uuid.uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=self.p,
                    request_id=self.r,
                    id=gate_run,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(t.gate).values(
                    project_id=self.p,
                    request_id=self.r,
                    gate_run_id=gate_run,
                    kind="plan",
                    target_revision=1,
                    revision=1,
                    digest=plan.digest,
                    design_bundle=bundle,
                    blockers=[],
                )
            )
            conn.execute(
                insert(t.approval).values(
                    project_id=self.p,
                    request_id=self.r,
                    id=uuid.uuid4().hex,
                    gate_run_id=gate_run,
                    gate="plan",
                    target_id=self.r,
                    revision=1,
                    digest=plan.digest,
                    design_bundle=bundle,
                    decision="approved",
                    actor_id=owner,
                    active=True,
                )
            )

    return Seed()


@pytest.fixture
def commit_case(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from sqlalchemy import select

    from aegisflow.api.artifacts import ArtifactScope
    from aegisflow.api.blobs import BlobStore
    from aegisflow.contracts.artifacts import SystemDesign
    from aegisflow.contracts.base import canonical_json, digest_of
    from aegisflow.execution.fake_plan_content import BUILDERS, _acceptance, _plan
    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.outputs import adapter_outputs

    def seed(stage_id="intake", *, touches_ui=False, final=False):
        at = datetime(2026, 12, 24, tzinfo=UTC)
        p = make_project("commit")
        r = make_request(p, status="running", base_sha="a" * 40, head_sha="b" * 40, touches_ui=touches_ui)
        run, attempt, task = (uuid.uuid4().hex for _ in range(3))
        stage = REGISTRY.stages[stage_id]
        with engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == r)).one()
            acceptance = _acceptance()
            plan = _plan(row, 1, row.base_sha, acceptance, REGISTRY, "TASK-001")
            steps = REGISTRY.expand(
                row.workflow,
                RequestFlags(touches_ui=touches_ui, touches_backend=False, has_approved_baseline=False),
                {"TASK-001": ()},
            )
            indices = [i for i, s in enumerate(steps) if s.stage_id == stage_id]
            index = indices[-1 if final else 0]
            conn.execute(
                insert(t.task).values(
                    project_id=p,
                    request_id=r,
                    id=task,
                    key="TASK-001",
                    title="Task",
                    status="running" if stage.scope == "task" and not final else "completed",
                    revision=1,
                    token_estimate=10,
                )
            )
            conn.execute(
                insert(t.stage_run).values(
                    project_id=p,
                    request_id=r,
                    id=run,
                    stage_id=stage_id,
                    scope="request" if final else stage.scope,
                    task_id=task if stage.scope == "task" and not final else None,
                    step_index=index,
                    plan_version=1,
                    status="running",
                    revision=1,
                )
            )
            lease = Lease(
                project_id=p,
                request_id=r,
                run_id=run,
                attempt_id=attempt,
                generation=1,
                policy_epoch=0,
                expires_at=at + timedelta(seconds=45),
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=p,
                    request_id=r,
                    stage_run_id=run,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                    holds_write=True,
                    lease_expires_at=lease.expires_at,
                    started_at=at,
                )
            )
            values: dict[str, Any] = {
                name: builder(row, 1, row.base_sha, acceptance, REGISTRY, "TASK-001")
                for name, builder in BUILDERS.items()
            }
            design = SystemDesign.model_validate(values["system_design"])

            def plan_with_design(version: int):
                value = _plan(row, version, row.base_sha, acceptance, REGISTRY, "TASK-001")
                value = value.model_copy(
                    update={
                        "design_digest": digest_of(design),
                        "tasks": tuple(
                            task.model_copy(
                                update={
                                    "design_refs": ("simulated-choice",),
                                    "allowed_files": ("README.md", "docs/architecture/decision.md"),
                                }
                            )
                            for task in value.tasks
                        ),
                    }
                )
                return value.model_copy(update={"digest": digest_of(value, {"digest"})})

            plan = plan_with_design(1)
            values["plan"] = plan.model_dump(mode="json")
            source, source_attempt = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=p,
                    request_id=r,
                    id=source,
                    stage_id=REGISTRY.workflows["feature"].planning[0],
                    scope="request",
                    status="succeeded",
                    revision=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=p,
                    request_id=r,
                    stage_run_id=source,
                    id=source_attempt,
                    generation=1,
                    policy_epoch=0,
                    ended_at=at,
                )
            )
            ids = {}
            for kind, value in values.items():
                data = artifact_row(
                    p, r, source, source_attempt, kind, content=value if isinstance(value, dict) else None
                )
                conn.execute(insert(t.artifact).values(**data))
                ids[kind] = data["id"]
            conn.execute(
                insert(t.plan).values(
                    project_id=p,
                    request_id=r,
                    version=1,
                    artifact_id=ids["plan"],
                    digest=plan.digest,
                    payload=plan.model_dump(mode="json"),
                )
            )
            for kind in ("design_spec", "tokens", "prototype", "diff", "handoff"):
                conn.execute(insert(t.artifact).values(**artifact_row(p, r, source, source_attempt, kind)))
            conn.execute(t.request.update().where(t.request.c.id == r).values(cursor=index))
        output = tmp_path / run
        output.mkdir()
        scope = ArtifactScope(
            output_dir=output,
            project_id=p,
            request_id=r,
            stage_run_id=run,
            attempt_id=attempt,
            task_id=task if stage.scope == "task" and not final else None,
            kind="diff",
            base_sha="a" * 40,
            head_sha="b" * 40,
            snapshot_id="snapshot",
        )
        verify = dict(
            scope="task" if stage.scope == "task" and not final else "request",
            snapshot_id="snapshot",
            head_sha="b" * 40,
            commands=[dict(cmd="test", exit_code=0, duration_s=1.0, output_tail="")],
            suites=[dict(id="unit", executed=1, passed=1, failed=0, skipped=0, test_ids=["test_works"])],
            passed=True,
        )
        values.update(
            verify=verify,
            security=dict(findings=[], llm_notes="", passed=True),
            review=dict(verdict="approve", must_fix=[], follow_up=[]),
            diff="change",
            handoff=dict(
                task_key="TASK-001",
                changed_files=["README.md"],
                decisions=[],
                open_questions=[],
                tests_added=[],
            ),
        )
        values["plan"] = plan_with_design(2).model_dump(mode="json")
        for kind in adapter_outputs(stage, "feature"):
            if kind not in values:
                continue
            value = values[kind]
            (output / (kind + ".json" if isinstance(value, dict) else kind)).write_bytes(
                canonical_json(value) if isinstance(value, dict) else value.encode()
            )
        return SimpleNamespace(
            p=p,
            r=r,
            run=run,
            task=task,
            lease=lease,
            scope=scope,
            stage=stage,
            store=BlobStore(tmp_path / "store"),
            at=at,
            output=output,
            values=values,
            ids=ids,
            index=index,
        )

    return seed


def run_jobs(engine, store, adapter=None, *, follow_base=False, policy=None, on_job_done=None):
    """Chạy các job đã phát cho đến khi không còn việc."""
    from sqlalchemy import text

    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.relay import relay

    adapter = adapter or FakeAdapter(REGISTRY)
    outcomes = []
    for _ in range(100):
        if follow_base:  # worker thật tải lại nhánh gốc trước khi chốt base; test đẩy thẳng vào kho đã có
            with engine.begin() as conn:
                conn.execute(text("UPDATE repository_binding SET refreshed_at = now()"))
        relay(engine, REGISTRY, follow_base=follow_base)
        with engine.connect() as conn:
            job = conn.execute(
                text("SELECT id, args FROM procrastinate_jobs WHERE status = 'todo' ORDER BY id LIMIT 1")
            ).first()
            # Worker thật nạp đúng bản đã ghim; ở đây chỉ cần khai cùng phiên bản.
            pinned = job and conn.scalar(
                text(
                    "SELECT r.agent_version FROM request r JOIN stage_run s"
                    " ON s.project_id = r.project_id AND s.request_id = r.id"
                    " WHERE s.project_id = :p AND s.id = :r"
                ),
                {"p": job.args["project_id"], "r": job.args["run_id"]},
            )
        if job is None:
            return outcomes
        outcomes.append(
            run_stage(
                engine,
                store,
                adapter,
                REGISTRY,
                policy or EnginePolicy(follow_base=follow_base, subject_version=pinned),
                job.args["project_id"],
                job.args["run_id"],
                "test-worker",
            )
        )
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = :id"), {"id": job.id}
            )
        if on_job_done is not None:
            on_job_done()
    raise AssertionError("job loop did not become idle")


@pytest.fixture
def active_transactions(engine):
    from sqlalchemy import event

    active = set()

    def begin(conn):
        active.add(conn)

    def end(conn):
        active.discard(conn)

    event.listen(engine, "begin", begin)
    event.listen(engine, "commit", end)
    event.listen(engine, "rollback", end)
    try:
        yield active
    finally:
        event.remove(engine, "begin", begin)
        event.remove(engine, "commit", end)
        event.remove(engine, "rollback", end)


@pytest.fixture
def manager_fix_off(engine, db):
    """Bộ hồi quy luật cũ chạy với công tắc Manager tắt, giữ nguyên assertion."""
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(
                key="manager_fix", value={"enabled": False}, revision=1, changed_by="test"
            )
        )
