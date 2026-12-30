from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, update

from aegisflow.context import agent_versions as av
from aegisflow.context.agent_statistics import candidates
from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403
from tests.context.test_agent_statistics_db import add_attempts, cheap_stage, pointer_row, seed_plan_risk
from tests.context.test_agent_versions import product as product


def test_tier_requires_ten_current_real_attempts(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    loaded = av.materialize(bundle)
    assert loaded.registry.route_rules is not None
    role = next(r for r, rule in loaded.registry.route_rules.roles.items() if rule.tier == "cheap")
    stage = next(k for k, v in loaded.registry.stages.items() if v.kind == "llm" and v.role == role)
    project = member_project("Statistics")
    seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == base.stage_run_id).values(stage_id=stage))
        excluded = [
            {"executor": "simulated"},
            {"executor": "unknown"},
            {"executor": "machine"},
            {"outcome": "cancelled"},
            {"outcome": "quota"},
            {"ended_at": now - timedelta(days=31)},
            {"subject_version": "a" * 64},
        ]
        for i, override in enumerate(excluded):
            values = dict(
                project_id=project,
                id=f"excluded-{i}",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=i + 100,
                policy_epoch=1,
                executor="real",
                outcome="failed",
                ended_at=now - timedelta(hours=1),
                subject_version=bundle.version,
            )
            conn.execute(insert(t.attempt).values(**(values | override)))
        for i in range(10):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"stats-{i}",
                    stage_run_id=base.stage_run_id,
                    request_id=base.request_id,
                    generation=i + 2,
                    policy_epoch=1,
                    executor="real",
                    outcome="failed",
                    ended_at=now - timedelta(hours=1),
                    subject_version=bundle.version,
                )
            )
            if i == 8:
                assert not any(
                    c.item == "model_tier" and c.role == role for c in candidates(conn, bundle, now)
                )
        result = [c for c in candidates(conn, bundle, now) if c.item == "model_tier" and c.role == role]
        assert len(result) == 1
        assert result[0].change["value"] == "strong"
        assert result[0].sample_size == 10
        assert len(result[0].evidence) == 10


def test_thresholds_and_risk_groups():
    from types import SimpleNamespace

    from aegisflow.context.agent_statistics import _cli, _tier, _tokens

    def sample(risk, cli, count, passed, near=0):
        return SimpleNamespace(
            role="tester",
            stage="stage",
            risk=risk,
            cli=cli,
            sample=count,
            passed=passed,
            near=near,
            evidence=[],
        )

    first = sample("low", "claude", 100, 40)
    second = sample("low", "codex", 100, 59)
    assert not _cli("tester", ("claude", "codex"), [first, second])
    second.passed = 60
    assert len(_cli("tester", ("claude", "codex"), [first, second])) == 1
    assert not _cli(
        "tester",
        ("claude", "codex"),
        [first, second, sample("high", "claude", 10, 8), sample("high", "codex", 10, 7)],
    )
    assert not _cli(
        "tester", ("claude", "codex"), [sample("low", "claude", 9, 0), sample("low", "codex", 10, 10)]
    )
    assert _tier("tester", [sample("low", None, 100, 59)])
    assert not _tier("tester", [sample("low", None, 100, 60)])
    assert not _tier("tester", [sample("low", None, 5, 0), sample("high", None, 5, 0)])
    assert not _tokens("tester", "stage", 10000, 20000, [sample(None, None, 100, 0, 9)])
    assert _tokens("tester", "stage", 10000, 20000, [sample(None, None, 100, 0, 10)])
    assert not _tokens("tester", "stage", 10000, 10000, [sample(None, None, 10, 0, 1)])


def test_tokens_require_ten_complete_attempts(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    registry = av.materialize(bundle).registry
    stage, config = next(
        (key, stage)
        for key, stage in registry.stages.items()
        if stage.kind == "llm"
        and stage.budget
        and stage.budget.max_tokens
        and all(
            not workflow.budget
            or workflow.budget.max_tokens is None
            or workflow.budget.max_tokens > stage.budget.max_tokens
            for workflow in registry.workflows.values()
            if key
            in (
                *workflow.planning,
                *workflow.after_plan,
                *workflow.design.stages,
                *workflow.per_task,
                *workflow.final.stages,
            )
        )
    )
    assert config.budget is not None and config.budget.max_tokens is not None
    limit = config.budget.max_tokens
    project = member_project("Token statistics")
    seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == base.stage_run_id).values(stage_id=stage))
        for i in range(10):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"token-attempt-{i}",
                    stage_run_id=base.stage_run_id,
                    request_id=base.request_id,
                    generation=i + 2,
                    policy_epoch=1,
                    executor="real",
                    outcome="passed",
                    ended_at=now - timedelta(hours=1),
                    subject_version=bundle.version,
                )
            )
            if i < 9:
                conn.execute(
                    insert(t.usage_record).values(
                        project_id=project,
                        id=f"usage-{i}",
                        attempt_id=f"token-attempt-{i}",
                        provider="fake",
                        payload={
                            "provider": "fake",
                            "adapter_namespace": "test",
                            "adapter_call_key": "9",
                            "input_total": limit,
                            "output_total": 0,
                            "total_status": "complete",
                        },
                    )
                )
        assert not any(c.item == "token_limit" and c.stage_id == stage for c in candidates(conn, bundle, now))
        conn.execute(
            insert(t.usage_record).values(
                project_id=project,
                id="usage-9",
                attempt_id="token-attempt-9",
                provider="fake",
                payload={
                    "provider": "fake",
                    "adapter_namespace": "test",
                    "adapter_call_key": "9",
                    "input_total": limit,
                    "output_total": 0,
                    "total_status": "complete",
                },
            )
        )
        result = [c for c in candidates(conn, bundle, now) if c.item == "token_limit" and c.stage_id == stage]
        assert len(result) == 1
        assert result[0].sample_size == 10
        assert result[0].change["stats"]["nearLimit"] == 10


def test_refresh_reuses_and_reopens_after_ten_new_attempts(product, engine, member_project, seed_gate):
    from aegisflow.context.agent_statistics import refresh

    root, settings = product
    bundle = av.installed_bundle(root, settings)
    registry = av.materialize(bundle).registry
    assert registry.route_rules is not None
    role = next(r for r, rule in registry.route_rules.roles.items() if rule.tier == "cheap")
    stage = next(k for k, v in registry.stages.items() if v.kind == "llm" and v.role == role)
    project = member_project("Private statistics")
    seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == base.stage_run_id).values(stage_id=stage))

    def add(start, end):
        with engine.begin() as conn:
            for i in range(start, end):
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        id=f"refresh-{i}",
                        stage_run_id=base.stage_run_id,
                        request_id=base.request_id,
                        generation=i + 2,
                        policy_epoch=1,
                        executor="real",
                        outcome="failed",
                        ended_at=now - timedelta(minutes=30) + timedelta(seconds=i),
                        subject_version=bundle.version,
                    )
                )

    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    add(0, 10)
    barrier = Barrier(2, timeout=10)

    def run_refresh():
        barrier.wait()
        return refresh(engine, bundle.version, now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_refresh) for _ in range(2)]
        assert sorted(f.result(timeout=30) for f in futures) == [0, 1]
    assert refresh(engine, bundle.version, now) == 0
    with engine.begin() as conn:
        row = conn.execute(select(t.agent_proposal)).one()
        assert row.revision == 1 and row.project_id is None
        assert "Private statistics" not in str(row.change)
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == row.id)
            .values(state="dismissed", dismissed_evidence_count=10)
        )
    add(10, 19)
    assert refresh(engine, bundle.version, now) == 0
    add(19, 20)
    assert refresh(engine, bundle.version, now) == 1
    with engine.begin() as conn:
        row = conn.execute(select(t.agent_proposal)).one()
        assert row.revision == 2
        assert row.change["stats"]["sample"] == 20
        conn.execute(update(t.agent_proposal).values(state="stale"))
    assert refresh(engine, bundle.version, now) == 1
    with engine.connect() as conn:
        assert conn.execute(select(t.agent_proposal.c.state)).scalar_one() == "open"


def test_database_cli_uses_plan_risk_and_exact_reversal(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    loaded = av.materialize(bundle)
    assert loaded.registry.route_rules is not None
    role, stage = cheap_stage(bundle)
    order = loaded.registry.route_rules.roles[role].cli
    project = member_project("CLI statistics")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=10, prefix="first", cli=order[0], passed=6)
    add_attempts(engine, project, bundle, run, count=10, prefix="second", cli=order[1], passed=8)
    with engine.connect() as conn:
        result = [c for c in candidates(conn, bundle, datetime.now(UTC)) if c.item == "cli_order"]
    assert len(result) == 1
    assert result[0].change["value"][:2] == [order[1], order[0]]
    assert result[0].change["stats"] == {
        "rule": "cli",
        "risk": "low",
        "sample": 20,
        "passed": 8,
        "otherSample": 10,
        "otherPassed": 6,
    }


def test_database_cli_needs_ten_and_cannot_mix_risk_groups(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    loaded = av.materialize(bundle)
    assert loaded.registry.route_rules is not None
    role, stage = cheap_stage(bundle)
    order = loaded.registry.route_rules.roles[role].cli
    project = member_project("CLI boundaries")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=9, prefix="nine", cli=order[0], passed=0)
    add_attempts(engine, project, bundle, run, count=10, prefix="ten", cli=order[1], passed=10)
    with engine.connect() as conn:
        assert not any(c.item == "cli_order" for c in candidates(conn, bundle, datetime.now(UTC)))
    project = member_project("CLI risk conflict")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=10, prefix="low-first", cli=order[0], passed=6)
    add_attempts(engine, project, bundle, run, count=10, prefix="low-second", cli=order[1], passed=8)
    with engine.begin() as conn:
        conn.execute(
            insert(t.plan).values(
                project_id=project,
                request_id=run.request_id,
                version=2,
                digest="b" * 64,
                payload={"tasks": [{"key": "TASK-1", "depends_on": [], "risk": "high"}]},
                artifact_id=conn.scalar(select(t.plan.c.artifact_id).where(t.plan.c.project_id == project)),
            )
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(plan_version=2))
    add_attempts(engine, project, bundle, run, count=10, prefix="high-first", cli=order[0], passed=8)
    add_attempts(engine, project, bundle, run, count=10, prefix="high-second", cli=order[1], passed=6)
    with engine.connect() as conn:
        assert not any(c.item == "cli_order" for c in candidates(conn, bundle, datetime.now(UTC)))


def test_database_tier_requires_strictly_below_sixty_percent(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    role, stage = cheap_stage(bundle)
    project = member_project("Tier boundary")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=10, prefix="tier", passed=5)
    with engine.connect() as conn:
        result = [c for c in candidates(conn, bundle, datetime.now(UTC)) if c.item == "model_tier"]
    assert [(c.role, c.change["value"]) for c in result] == [(role, "strong")]
    with engine.begin() as conn:
        conn.execute(update(t.attempt).where(t.attempt.c.id == "tier-5").values(outcome="passed"))
    with engine.connect() as conn:
        assert not any(c.item == "model_tier" for c in candidates(conn, bundle, datetime.now(UTC)))


@pytest.mark.parametrize("name", ("executor", "outcome", "ended_at", "old", "subject_version"))
def test_database_excluded_attempts_each_remove_the_suggestion(
    product, engine, member_project, seed_gate, name
):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    role, stage = cheap_stage(bundle)
    project = member_project("Excluded " + name)
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=9, prefix=name, passed=0)
    values = {
        "project_id": project,
        "id": name + "-excluded",
        "stage_run_id": run.id,
        "request_id": run.request_id,
        "generation": 20,
        "policy_epoch": 1,
        "executor": "real",
        "outcome": "failed",
        "ended_at": datetime.now(UTC) - timedelta(hours=1),
        "subject_version": bundle.version,
        "cli": None,
    }
    if name == "executor":
        values["executor"] = "simulated"
    elif name == "outcome":
        values["outcome"] = "cancelled"
    elif name == "ended_at":
        values["ended_at"] = None
        values["outcome"] = None
    elif name == "old":
        values["ended_at"] = datetime.now(UTC) - timedelta(days=31)
    else:
        values["subject_version"] = "f" * 64
    with engine.begin() as conn:
        conn.execute(insert(t.attempt).values(**values))
    with engine.connect() as conn:
        assert not any(
            c.role == role and c.item == "model_tier" for c in candidates(conn, bundle, datetime.now(UTC))
        )


def test_database_evidence_is_fifty_newest_with_fixed_tie_break(product, engine, member_project, seed_gate):
    root, settings = product
    bundle = av.installed_bundle(root, settings)
    _, stage = cheap_stage(bundle)
    project = member_project("Evidence ordering")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    ids = add_attempts(
        engine,
        project,
        bundle,
        run,
        count=60,
        prefix="evidence",
        passed=0,
        ended_at=datetime.now(UTC).replace(microsecond=0),
    )
    with engine.connect() as conn:
        result = next(c for c in candidates(conn, bundle, datetime.now(UTC)) if c.item == "model_tier")
    assert result.evidence == tuple((project, identifier) for identifier in sorted(ids, reverse=True)[:50])


def test_database_statistics_use_only_active_edited_snapshot(
    product, engine, member_project, seed_gate, owner
):
    root, settings = product
    original = av.installed_bundle(root, settings)
    loaded = av.materialize(original)
    assert loaded.registry.route_rules is not None
    role, stage = cheap_stage(original)
    old_order = loaded.registry.route_rules.roles[role].cli
    edited = av.apply_changes(original, av.Changes(cli_order={role: (old_order[1], old_order[0])}))
    project = member_project("Edited statistics")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(
        engine,
        project,
        original,
        run,
        count=10,
        prefix="old",
        cli=old_order[0],
        passed=0,
        version=original.version,
    )
    add_attempts(
        engine,
        project,
        original,
        run,
        count=10,
        prefix="old-good",
        cli=old_order[1],
        passed=10,
        version=original.version,
    )
    add_attempts(
        engine,
        project,
        edited,
        run,
        count=10,
        prefix="new-first",
        cli=old_order[1],
        passed=6,
        version=edited.version,
    )
    add_attempts(
        engine,
        project,
        edited,
        run,
        count=10,
        prefix="new-second",
        cli=old_order[0],
        passed=8,
        version=edited.version,
    )
    with engine.begin() as conn:
        av.save(conn, original, "installed", original.version)
        av.save(conn, edited, "edited", original.version)
        conn.execute(insert(t.evaluation_version).values(**pointer_row(edited, owner)))
    with engine.connect() as conn:
        result = [c for c in candidates(conn, original, datetime.now(UTC)) if c.item == "cli_order"]
    assert len(result) == 1 and result[0].change["value"][:2] == [old_order[0], old_order[1]]


def test_refresh_preserves_drafted_and_rejected_rows(product, engine, member_project, seed_gate):
    from aegisflow.context.agent_statistics import refresh

    root, settings = product
    bundle = av.installed_bundle(root, settings)
    loaded = av.materialize(bundle)
    assert loaded.registry.route_rules is not None
    role, stage = cheap_stage(bundle)
    order = loaded.registry.route_rules.roles[role].cli
    project = member_project("Refresh states")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=10, prefix="refresh-first", cli=order[0], passed=0)
    add_attempts(engine, project, bundle, run, count=10, prefix="refresh-second", cli=order[1], passed=10)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    assert refresh(engine, bundle.version, now) == 2
    with engine.begin() as conn:
        rows = conn.execute(select(t.agent_proposal)).all()
        assert {row.item for row in rows} == {"cli_order", "model_tier"}
        for row in rows:
            conn.execute(
                update(t.agent_proposal)
                .where(t.agent_proposal.c.id == row.id)
                .values(state="drafted" if row.item == "cli_order" else "rejected")
            )
        before = {
            row.item: (row.state, row.revision, row.change)
            for row in conn.execute(select(t.agent_proposal)).all()
        }
    assert refresh(engine, bundle.version, now) == 0
    with engine.connect() as conn:
        after = {
            row.item: (row.state, row.revision, row.change)
            for row in conn.execute(select(t.agent_proposal)).all()
        }
    assert after == {
        item: ("drafted" if item == "cli_order" else "rejected", revision, change)
        for item, (_, revision, change) in before.items()
    }


def test_refresh_discards_work_when_pointer_moves_before_lock(
    product, engine, member_project, seed_gate, monkeypatch, owner
):
    from aegisflow.context.agent_statistics import refresh
    from aegisflow.evaluation import pointer

    root, settings = product
    original = av.installed_bundle(root, settings)
    stage = next(iter(av.materialize(original).config.prompts))
    edited = av.apply_changes(original, av.Changes(prompts={stage: "Edited."}))
    project = member_project("Pointer moved")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, original, run, count=10, prefix="pointer-attempt", passed=0)
    with engine.begin() as conn:
        av.save(conn, original, "installed", original.version)
        av.save(conn, edited, "edited", original.version)
    real = pointer.lock_latest

    def move(conn):
        conn.execute(insert(t.evaluation_version).values(**pointer_row(edited, owner)))
        return real(conn)

    monkeypatch.setattr(pointer, "lock_latest", move)
    assert refresh(engine, original.version, datetime.now(UTC)) == 0
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_proposal.c.id)) is None
