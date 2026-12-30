import pytest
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
from tests.orchestration.test_agent_runtime import activate


@pytest.mark.parametrize(
    "kind,code",
    [
        ("missing", "snapshot_missing"),
        ("corrupt", "snapshot_corrupt"),
        ("invalid", "snapshot_invalid"),
        ("incompatible", "snapshot_incompatible"),
    ],
)
def test_broken_snapshot_blocks_only_its_request(
    engine,
    db,
    product,
    make_project,
    make_request,
    tmp_path,
    kind,
    code,
    monkeypatch,
):
    bundle = av.installed_bundle(*product)
    loaded = av.materialize(bundle)
    other = av.apply_changes(
        bundle, av.Changes(prompts={next(iter(loaded.config.prompts)): "Other prompt.\n"})
    )
    content = bundle.model_dump(mode="json")
    version, subject = bundle.version, bundle.subject.model_dump(mode="json")
    digest = av.content_digest(content)
    if kind == "corrupt":
        content["files"][0]["data"] += "changed"
    elif kind == "invalid":
        content["files"][0]["path"] = "../invalid"
        digest = av.content_digest(content)
    elif kind == "incompatible":
        changed = bundle.subject.model_copy(update={"compiler": "f" * 64})
        version, subject = changed.version, changed.model_dump(mode="json")
        content["subject"] = subject
        digest = av.content_digest(content)
    with engine.begin() as conn:
        av.save(conn, other, "edited", bundle.version)
        if kind == "missing":
            av.save(conn, bundle, "installed", bundle.version)
        else:
            conn.execute(
                t.agent_snapshot.insert().values(
                    version=version,
                    base_version=bundle.version,
                    content_digest=digest,
                    content=content,
                    subject=subject,
                    origin="installed",
                )
            )
    if kind == "missing":
        real = av.load

        def unavailable(row):
            return real(None if row is not None and row.version == bundle.version else row)

        monkeypatch.setattr(av, "load", unavailable)
    project = make_project("broken")
    bad = make_request(project, agent_version=version, base_sha="a" * 40)
    good = make_request(project, agent_version=other.version, base_sha="a" * 40)
    runtime = AgentRuntime(
        engine, FakeAdapter(loaded.registry), loaded.registry, EnginePolicy(subject_version=bundle.version)
    )
    av.clear_cache()
    assert redeliver(engine, loaded.registry, resolver=runtime.registry, limit=1) == 1
    run_until_idle(
        engine,
        BlobStore(tmp_path),
        runtime.installed.adapter,
        loaded.registry,
        runtime.installed.policy,
        runtime=runtime,
    )
    with engine.connect() as conn:
        rows = {row.id: row for row in conn.execute(select(t.request))}
        assert rows[bad].status == "blocked" and rows[bad].blocked_reason == code
        assert rows[good].status == "waiting_approval"
        assert conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == bad)) is None
        assert conn.scalar(select(t.reservation.c.id).where(t.reservation.c.request_id == bad)) is None


def test_disk_error_leaves_queued_and_does_not_starve_others(
    engine,
    db,
    product,
    make_project,
    make_request,
    tmp_path,
    monkeypatch,
):
    bundle = av.installed_bundle(*product)
    loaded = av.materialize(bundle)
    other = av.apply_changes(
        bundle, av.Changes(prompts={next(iter(loaded.config.prompts)): "Other prompt.\n"})
    )
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        av.save(conn, other, "edited", bundle.version)
    project = make_project("disk")
    bad = make_request(project, agent_version=bundle.version, base_sha="a" * 40)
    good = make_request(project, agent_version=other.version, base_sha="a" * 40)
    runtime = AgentRuntime(
        engine, FakeAdapter(loaded.registry), loaded.registry, EnginePolicy(subject_version=bundle.version)
    )
    real = av.materialize

    def build(item):
        if item.version == bundle.version:
            raise OSError("disk")
        return real(item)

    av.clear_cache()
    monkeypatch.setattr(av, "materialize", build)
    for _ in range(2):
        redeliver(engine, loaded.registry, resolver=runtime.registry, limit=1)
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.id).where(t.stage_run.c.request_id == good)) is not None
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == bad)) == "planning"
    monkeypatch.setattr(av, "materialize", real)
    assert (
        run_until_idle(
            engine,
            BlobStore(tmp_path),
            runtime.installed.adapter,
            loaded.registry,
            runtime.installed.policy,
            runtime=runtime,
        )
        > 0
    )
    with engine.connect() as conn:
        assert {row.status for row in conn.execute(select(t.request))} == {"waiting_approval"}


def test_legacy_adoption_redelivers_in_one_drain(
    engine,
    db,
    product,
    owner,
    make_project,
    make_request,
    tmp_path,
):
    bundle = av.installed_bundle(*product)
    loaded = av.materialize(bundle)
    edited = av.apply_changes(
        bundle, av.Changes(prompts={next(iter(loaded.config.prompts)): "Active prompt.\n"})
    )
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    activate(engine, edited, owner, 1)
    project = make_project("legacy")
    request = make_request(project, base_sha="a" * 40)
    runtime = AgentRuntime(
        engine, FakeAdapter(loaded.registry), loaded.registry, EnginePolicy(subject_version=bundle.version)
    )
    assert (
        run_until_idle(
            engine,
            BlobStore(tmp_path),
            runtime.installed.adapter,
            loaded.registry,
            runtime.installed.policy,
            runtime=runtime,
        )
        > 0
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request)).one()
        assert row.agent_version == edited.version and row.status == "waiting_approval"
        assert set(conn.scalars(select(t.attempt.c.subject_version))) == {edited.version}


def test_resolver_runs_without_transaction_and_changed_pin_waits(
    engine,
    db,
    product,
    make_project,
    make_request,
    active_transactions,
):
    bundle = av.installed_bundle(*product)
    loaded = av.materialize(bundle)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    project = make_project("race")
    request = make_request(project, base_sha="a" * 40)
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2, timeout=10)

    def adopt():
        barrier.wait()
        with engine.begin() as conn:
            conn.execute(
                update(t.request).where(t.request.c.id == request).values(agent_version=bundle.version)
            )
        barrier.wait()

    def resolve(version):
        assert not active_transactions
        assert version is None
        barrier.wait()
        barrier.wait()
        return loaded.registry

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(adopt)
        assert redeliver(engine, loaded.registry, resolver=resolve) == 0
        future.result(timeout=10)
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.id)) is None


@pytest.mark.parametrize("fenced", [False, True])
def test_dead_attempt_is_reclaimed_even_when_its_snapshot_is_broken(engine, commit_case, fenced):
    """Bản hỏng chặn request, nhưng không được giữ quyền ghi hay để lượt phục hồi dở dang mãi."""
    from aegisflow.context.agent_bundle import AgentVersionError
    from aegisflow.orchestration import recovery
    from tests.orchestration import test_recovery as helper

    case = commit_case()
    if fenced:
        with engine.begin() as conn:
            assert recovery.fence_expired(conn, helper.expired(case), now=case.lease.expires_at)

    def broken(version):
        raise AgentVersionError("snapshot_corrupt")

    decision = recovery.recover(
        engine,
        helper.expired(case),
        lambda _: helper.CLEAR,
        registry=helper.REGISTRY,
        policy=helper.POLICY,
        now=case.lease.expires_at,
        resolver=broken,
    )
    assert decision.action == ("finished" if fenced else "nothing")
    with engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.r)).one()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == case.lease.attempt_id)).one()
        assert request.status == "blocked" and request.blocked_reason == "snapshot_corrupt"
        assert not attempt.holds_write and attempt.ended_at is not None
        # Không còn lượt nào để vòng phục hồi quay lại.
        assert recovery.scan_expired(conn, now=case.lease.expires_at) == ()


def test_first_approval_of_a_pinned_plan_is_not_stale(
    client, signed_in, app, engine, product, member_project, bind_repository, tmp_path
):
    """Worker mở cổng và API duyệt cổng phải tính cùng một phạm vi."""
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration import test_simulation_faults as faults

    bundle = av.installed_bundle(*product)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    project = member_project("pinned-gate")
    bind_repository(project)
    store = BlobStore(tmp_path)
    created = create_and_drain(client, signed_in, engine, store, project, drain=False)
    registry = av.materialize(bundle).registry
    run_until_idle(
        engine, store, FakeAdapter(registry), registry, EnginePolicy(subject_version=bundle.version)
    )
    row = faults.request_row(engine, created.id)
    assert row.agent_version == bundle.version and row.status == "waiting_approval"
    faults.approve(client, signed_in, engine, project)
