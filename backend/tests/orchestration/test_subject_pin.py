import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, NotClaimed, claim, fence
from aegisflow.orchestration.policy import EnginePolicy
from tests.context.test_agent_versions import product as product
from tests.context.test_agent_versions import row


@pytest.fixture
def versions(engine, product):
    base = av.installed_bundle(*product)
    stage = next(iter(av.load(row(base)).config.prompts))
    edited = av.apply_changes(base, av.Changes(prompts={stage: "Prompt mới.\n"}))
    with engine.begin() as conn:
        av.save(conn, base, "installed", base.version)
        av.save(conn, edited, "edited", base.version)
    return base.version, edited.version


def pin(engine, seed, version):
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == seed[1]).values(agent_version=version))


@pytest.fixture
def activate(engine, owner):
    def write(revision, version):
        with engine.begin() as conn:
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=revision,
                    subject_version=version,
                    subject={},
                    action="activate",
                    profile="linux",
                    reason="test",
                    actor_id=owner,
                    command_key=str(revision),
                )
            )

    return write


def take(engine, seed, version):
    project, _, run = seed
    with engine.begin() as conn:
        return claim(conn, project, run, "w", policy=EnginePolicy(subject_version=version))


def pinned(engine, attempt_id):
    with engine.connect() as conn:
        return conn.scalar(select(t.attempt.c.subject_version).where(t.attempt.c.id == attempt_id))


def test_without_a_choice_the_attempt_pins_what_the_worker_loaded(engine, run_seed, versions):
    OLD, _ = versions
    lease = take(engine, run_seed(), OLD)
    assert isinstance(lease, Lease) and pinned(engine, lease.attempt_id) == OLD


def test_running_attempt_keeps_its_version_over_an_activation(engine, run_seed, activate, versions):
    OLD, NEW = versions
    activate(1, OLD)
    running, waiting = run_seed(), run_seed()
    pin(engine, running, OLD)
    pin(engine, waiting, OLD)
    lease = take(engine, running, OLD)
    assert isinstance(lease, Lease)
    activate(2, NEW)
    with engine.begin() as conn:
        assert fence(conn, lease) is not None
    assert pinned(engine, lease.attempt_id) == OLD
    assert take(engine, waiting, NEW) == NotClaimed(reason="version_not_loaded")
    fresh = take(engine, waiting, OLD)
    assert isinstance(fresh, Lease) and pinned(engine, fresh.attempt_id) == OLD
    later = run_seed()
    pin(engine, later, NEW)
    activate(3, OLD)
    assert take(engine, later, OLD) == NotClaimed(reason="version_not_loaded")
    after = take(engine, later, NEW)
    assert isinstance(after, Lease) and pinned(engine, after.attempt_id) == NEW


def test_worker_that_does_not_know_its_version_waits_once_one_is_chosen(engine, run_seed, versions):
    OLD, _ = versions
    seed = run_seed()
    pin(engine, seed, OLD)
    assert take(engine, seed, None) == NotClaimed(reason="version_not_loaded")
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == seed[2])) == "queued"


@pytest.mark.parametrize("history", ["same", "mixed", "missing", "unknown", "partial"])
def test_legacy_attempt_evidence(engine, run_seed, versions, history):
    OLD, NEW = versions
    seed = run_seed()
    recorded = {
        "same": (OLD, OLD),
        "mixed": (OLD, NEW),
        "missing": ("c" * 64,),
        "unknown": (None,),
        "partial": (OLD, None),
    }[history]
    with engine.begin() as conn:
        for index, version in enumerate(recorded):
            conn.execute(
                insert(t.attempt).values(
                    project_id=seed[0],
                    request_id=seed[1],
                    stage_run_id=seed[2],
                    id=f"{seed[1]}-{index}",
                    generation=index + 1,
                    policy_epoch=0,
                    subject_version=version,
                    holds_write=False,
                )
            )
    outcome = take(engine, seed, OLD)
    with engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == seed[1])).one()
        if history in ("same", "partial"):
            assert isinstance(outcome, Lease)
            assert request.agent_version == OLD and pinned(engine, outcome.attempt_id) == OLD
        else:
            assert outcome == NotClaimed(reason="agent_version_unknown")
            assert request.agent_version is None
            assert request.status == "blocked" and request.blocked_reason == "agent_version_unknown"


def test_legacy_two_claims_adopt_once(engine, run_seed, versions):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    OLD, _ = versions
    seed = run_seed()
    barrier = Barrier(2, timeout=10)

    def run(_):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return claim(conn, seed[0], seed[2], "worker", policy=EnginePolicy(subject_version=OLD))

    with ThreadPoolExecutor(2) as pool:
        outcomes = tuple(pool.map(run, range(2)))
    assert sum(isinstance(value, Lease) for value in outcomes) == 1
    assert NotClaimed(reason="not_queued") in outcomes
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.agent_version).where(t.request.c.id == seed[1])) == OLD
        assert len(tuple(conn.scalars(select(t.attempt.c.id).where(t.attempt.c.request_id == seed[1])))) == 1


def test_null_worker_and_request_preserve_simulation(engine, run_seed):
    seed = run_seed()
    lease = take(engine, seed, None)
    assert isinstance(lease, Lease) and pinned(engine, lease.attempt_id) is None


def test_claim_uses_loaded_registry_budget(engine, run_seed, product):
    bundle = av.installed_bundle(*product)
    base = av.load(row(bundle))
    stage = next(key for key in base.registry.workflows["feature"].planning if key in base.config.prompts)
    edited = av.apply_changes(bundle, av.Changes(token_limit={stage: 1234}))
    loaded = av.load(row(edited))
    with engine.begin() as conn:
        av.save(conn, edited, "edited", bundle.version)
    seed = run_seed()
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == seed[2]).values(stage_id=stage))
    pin(engine, seed, edited.version)
    with engine.begin() as conn:
        lease = claim(
            conn,
            seed[0],
            seed[2],
            "worker",
            policy=EnginePolicy(subject_version=edited.version),
            registry=loaded.registry,
        )
    assert isinstance(lease, Lease)
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.reservation.c.reserved_tokens).where(t.reservation.c.attempt_id == lease.attempt_id)
            )
            == 1234
        )


def test_legacy_no_attempt_adopts_effective_then_waits(engine, run_seed, versions, activate):
    old, new = versions
    activate(1, new)
    seed = run_seed()
    assert take(engine, seed, old) == NotClaimed(reason="version_not_loaded")
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.agent_version).where(t.request.c.id == seed[1])) == new
        assert conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == seed[1])) is None
    activate(2, old)
    lease = take(engine, seed, new)
    assert isinstance(lease, Lease) and pinned(engine, lease.attempt_id) == new
