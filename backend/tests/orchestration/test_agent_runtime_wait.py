from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.agent_runtime import AgentRuntime
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import redeliver
from aegisflow.orchestration.worker import run_until_idle
from tests.context.test_agent_versions import product as product
from tests.orchestration.test_claim_route import llm_seed as llm_seed


def test_quota_wake_uses_pinned_cli_rules(engine, db, product, llm_seed):
    from datetime import UTC, datetime, timedelta

    from aegisflow.orchestration.quota_wait import wake_ready
    from tests.orchestration.test_claim_route import account, policy, profile

    bundle = av.installed_bundle(*product)
    installed = av.materialize(bundle)
    stage = next(
        key
        for key in installed.registry.workflows["feature"].planning
        if installed.registry.stages[key].role == "planner"
    )
    role = installed.registry.stages[stage].role
    edited = av.apply_changes(bundle, av.Changes(cli_order={role: ("codex",)}))
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        av.save(conn, edited, "edited", bundle.version)
    project, request, run = llm_seed()
    profile(engine, "claude")
    profile(engine, "codex")
    at = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(agent_version=edited.version))
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run)
            .values(reason="quota", not_before=at + timedelta(hours=1))
        )
        account(conn, cli="claude")
        identity = account(conn, cli="codex", quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    runtime = AgentRuntime(engine, FakeAdapter(installed.registry), installed.registry, policy())
    assert wake_ready(engine, installed.registry, policy(), resolver=runtime.registry) == 0
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == run)) == "quota"
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(quota_exhausted_at=None, next_try_at=None)
        )
    assert wake_ready(engine, installed.registry, policy(), resolver=runtime.registry) == 1


def test_stage_disk_error_is_redelivered_after_job_is_consumed(
    engine,
    db,
    product,
    make_project,
    make_request,
    tmp_path,
    monkeypatch,
):
    bundle = av.installed_bundle(*product)
    installed = av.materialize(bundle)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    project = make_project("retry-disk")
    request = make_request(project, base_sha="a" * 40, agent_version=bundle.version)
    runtime = AgentRuntime(
        engine,
        FakeAdapter(installed.registry),
        installed.registry,
        EnginePolicy(subject_version=bundle.version),
    )
    redeliver(engine, installed.registry, resolver=runtime.registry)
    runtime = AgentRuntime(engine, runtime.installed.adapter, installed.registry, runtime.installed.policy)
    av.clear_cache()
    real = av.materialize

    def full(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(av, "materialize", full)
    store = BlobStore(tmp_path)
    assert (
        run_until_idle(
            engine,
            store,
            runtime.installed.adapter,
            installed.registry,
            runtime.installed.policy,
            runtime=runtime,
        )
        == 0
    )
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.request_id == request)) == "queued"
        )
        assert conn.scalar(select(t.attempt.c.id)) is None
        assert conn.scalar(select(t.reservation.c.id)) is None
    monkeypatch.setattr(av, "materialize", real)
    assert (
        run_until_idle(
            engine,
            store,
            runtime.installed.adapter,
            installed.registry,
            runtime.installed.policy,
            runtime=runtime,
        )
        > 0
    )
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == request)) == "waiting_approval"
