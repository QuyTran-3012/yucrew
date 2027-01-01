"""Claim ghim route dưới khóa, không gọi CLI hay dùng credential thật."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, NotClaimed, claim
from aegisflow.orchestration.cli_scope import gate_scope
from aegisflow.orchestration.policy import EnginePolicy
from tests.api.test_gate_scope import profile
from tests.orchestration.conftest import REGISTRY, expanded_stage

NOW = datetime(2026, 12, 26, tzinfo=UTC)


@pytest.fixture
def llm_seed(run_seed, engine):
    def seed(**kwargs):
        p, r, run = run_seed(**kwargs)
        stage, step_index = expanded_stage("planner")
        with engine.begin() as conn:
            conn.execute(
                update(t.stage_run)
                .where(t.stage_run.c.id == run)
                .values(stage_id=stage, step_index=step_index)
            )
        return p, r, run

    return seed


def policy():
    return EnginePolicy(
        select_accounts=True,
        model_defaults=tuple(
            (cli, tier, tier) for cli in ("claude", "codex") for tier in ("cheap", "strong")
        ),
    )


def account(conn, cli="claude", **values):
    identity = uuid4().hex
    conn.execute(
        insert(t.runtime_account).values(
            id=identity,
            provider="anthropic" if cli == "claude" else "openai",
            label="Fake",
            status="active",
            **values,
        )
    )
    for model in ("cheap", "strong"):
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id=identity,
                model=model,
                status="available",
                source="fake",
                checked_at=NOW,
            )
        )
    return identity


def routed(conn, p, run, **kwargs):
    return claim(conn, p, run, "worker", policy=policy(), now=NOW, **kwargs)


def test_design_review_author_comes_from_design_attempt_when_planner_ran_later():
    from types import SimpleNamespace

    from aegisflow.orchestration.claim_route import author_cli_for_stage

    design = SimpleNamespace(
        stage_id="system_design", reason=None, error_kind=None, status="succeeded", cli="claude"
    )
    planner = SimpleNamespace(stage_id="plan", reason=None, error_kind=None, status="succeeded", cli="codex")
    assert author_cli_for_stage((planner, design), {}, "system_design_review") == "claude"


def row(conn, table):
    return conn.execute(select(table)).one()


def scoped(conn, task_run_seed):
    p, r, run, task, dependency = task_run_seed(conn)
    task_run_seed.approve(conn)
    conn.execute(update(t.task).where(t.task.c.id == dependency).values(status="completed"))
    plan = row(conn, t.plan)
    # Fixture cũ không có scope: tạo approval mới thay vì sửa bằng chứng bất biến.
    approval = dict(row(conn, t.approval)._mapping)
    conn.execute(text("DELETE FROM approval"))
    conn.execute(insert(t.approval).values(approval | gate_scope(conn, REGISTRY, plan, ("claude",))))
    return p, r, run, task


def test_planner_enabled_route_order_epoch_and_probe(engine, db, llm_seed):
    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        account(conn, position=2)
        chosen = account(
            conn, position=1, epoch=3, quota_exhausted_at=NOW - timedelta(hours=1), next_try_at=NOW
        )
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
        attempt = row(conn, t.attempt)
        assert (attempt.cli, attempt.model, attempt.account_id, attempt.account_epoch) == (
            "claude",
            "strong",
            chosen,
            3,
        )
        assert attempt.route_rule_version == row(conn, t.request).route_rule_version
        assert row(conn, t.logical_step_account).pinned_cli == "claude"
        decision = row(conn, t.manager_decision)
        assert decision.attempt_id == attempt.id and decision.after["account_id"] == chosen
        probe = conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == chosen)).one()
        assert (probe.probe_attempt_id, probe.probe_lease_expires_at) == (attempt.id, result.expires_at)


@pytest.mark.parametrize("count", [1, 2])
def test_two_requests_lock_accounts_before_spawn(engine, db, llm_seed, count):
    profile(engine, "claude")
    first = llm_seed()
    second = llm_seed(project=first[0])
    with engine.begin() as conn:
        for _ in range(count):
            account(conn, max_parallel=1)
    barrier = Barrier(2, timeout=10)

    def race(seed):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return routed(conn, seed[0], seed[2])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(race, (first, second)))
    assert sum(isinstance(result, Lease) for result in results) == count
    if count == 1:
        assert next(result.reason for result in results if isinstance(result, NotClaimed)) == "busy"
    with engine.connect() as conn:
        attempts = conn.execute(select(t.attempt)).all()
        assert len({attempt.account_id for attempt in attempts}) == count
        if count == 1:
            queued = conn.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).one()
            assert queued.not_before == NOW + timedelta(seconds=30)
        assert all(a.needs_signin_at is None for a in conn.execute(select(t.runtime_account)))
        assert conn.scalar(select(func.count()).select_from(t.reservation)) == count


@pytest.mark.parametrize("change", ["legacy", "digest", "version", "base", "disabled"])
def test_invalid_approval_scope_blocks(engine, db, task_run_seed, change):
    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        account(conn)
        if change == "legacy":
            approval = dict(row(conn, t.approval)._mapping)
            conn.execute(text("DELETE FROM approval"))
            conn.execute(
                insert(t.approval).values(
                    approval
                    | dict.fromkeys(("enabled_clis", "scope_digest", "config_version", "scope_plan_version"))
                )
            )
        elif change == "digest":
            conn.execute(update(t.plan).values(digest="changed"))
        elif change == "version":
            plan = dict(row(conn, t.plan)._mapping)
            conn.execute(insert(t.plan).values(plan | {"version": 2}))
        elif change == "base":
            conn.execute(update(t.request).values(base_sha="b" * 40))
        else:
            conn.execute(update(t.runtime_profile).values(status="disabled", enabled_at=None))
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed)
        assert row(conn, t.request).status == "blocked"
        assert row(conn, t.request).blocked_reason == (
            "cli_not_allowed" if change == "disabled" else "approval_scope"
        )
        assert conn.scalar(select(func.count()).select_from(t.reservation)) == 0
        assert (
            conn.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.stage_run_id == run))
            == 0
        )


@pytest.mark.parametrize("approved_again", [False, True])
def test_codex_enabled_after_approval_waits_for_new_approval(engine, db, task_run_seed, approved_again):
    profile(engine, "claude")
    profile(engine, "codex")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        claude = account(conn)
        codex = account(conn, "codex")
        if approved_again:
            approval = dict(row(conn, t.approval)._mapping)
            conn.execute(text("DELETE FROM approval"))
            conn.execute(
                insert(t.approval).values(
                    approval | gate_scope(conn, REGISTRY, row(conn, t.plan), ("claude", "codex"))
                )
            )
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == result.attempt_id)).one()
        assert attempt.account_id == (codex if approved_again else claude)


@pytest.mark.parametrize("state", ["quota", "busy", "signin", "model"])
def test_wait_refused_no_attempt_or_reservation(engine, db, llm_seed, state):
    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        values: dict[str, Any] = {}
        if state == "quota":
            values = dict(quota_exhausted_at=NOW, next_try_at=NOW + timedelta(minutes=30))
        elif state == "busy":
            values = dict(rate_limited_until=NOW + timedelta(seconds=30))
        elif state == "signin":
            values = dict(needs_signin_at=NOW, needs_signin_code="auth")
        identity = account(conn, **values)
        if state == "model":
            conn.execute(update(t.runtime_account_model).values(status="not_allowed"))
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed)
        assert conn.scalar(select(func.count()).select_from(t.attempt)) == 0
        assert conn.scalar(select(func.count()).select_from(t.reservation)) == 0
        if state in ("quota", "busy"):
            queued = row(conn, t.stage_run)
            assert queued.status == "queued" and queued.not_before == values.get(
                "next_try_at", values.get("rate_limited_until")
            )
            assert row(conn, t.request).status == "running"
        else:
            decision = row(conn, t.manager_decision)
            assert [identity, "needs_signin" if state == "signin" else "model_not_allowed"] in decision.after[
                "skipped"
            ]


def test_claim_rollback_and_route_immutable(engine, db, llm_seed):
    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        account(conn)
    with pytest.raises(RuntimeError, match="crash"):
        with engine.begin() as conn:
            assert isinstance(routed(conn, p, run), Lease)
            raise RuntimeError("crash")
    with engine.begin() as conn:
        for table in (t.attempt, t.reservation, t.logical_step_account, t.manager_decision):
            assert conn.scalar(select(func.count()).select_from(table)) == 0
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(update(t.attempt).values(model="changed"))


def finish(conn, lease, *, failed=False):
    conn.execute(
        update(t.attempt)
        .where(t.attempt.c.id == lease.attempt_id)
        .values(
            holds_write=False,
            ended_at=NOW,
            error_kind="test_fail" if failed else None,
        )
    )
    conn.execute(
        update(t.stage_run)
        .where(t.stage_run.c.id == lease.run_id)
        .values(
            status="failed" if failed else "succeeded",
        )
    )


def test_retry_new_run_keeps_cli_when_preferred_recovers(engine, db, llm_seed):
    profile(engine, "claude")
    profile(engine, "codex")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        claude = account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
        codex = account(conn, "codex")
        first = routed(conn, p, run)
        assert isinstance(first, Lease)
        assert row(conn, t.attempt).account_id == codex
        finish(conn, first, failed=True)
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == claude)
            .values(
                quota_exhausted_at=None,
                next_try_at=None,
            )
        )
        new = dict(conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()._mapping)
        new.pop("seq")
        new_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(new | {"id": new_id, "status": "queued", "run_no": new["run_no"] + 1})
        )
        second = routed(conn, p, new_id)
        assert isinstance(second, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == second.attempt_id)).one()
        assert (attempt.cli, attempt.account_id) == ("codex", codex)
        assert row(conn, t.logical_step_account).pinned_cli == "codex"


@pytest.mark.parametrize(
    "risk,repair,model",
    [("low", False, "cheap"), ("med", False, "cheap"), ("high", False, "strong"), ("low", True, "strong")],
)
def test_risk_and_repair_model(engine, db, task_run_seed, risk, repair, model):
    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, task = scoped(conn, task_run_seed)
        plan = row(conn, t.plan)
        payload = plan.payload
        for item in payload["tasks"]:
            if item["key"] == "TARGET":
                item["risk"] = risk
        conn.execute(update(t.plan).values(payload=payload))
        account(conn)
        if repair:
            first = routed(conn, p, run)
            assert isinstance(first, Lease)
            finish(conn, first, failed=True)
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(status="queued"))
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == result.attempt_id)).one()
        assert attempt.model == model


@pytest.mark.parametrize("author_cli", ["claude", "codex"])
def test_reviewer_records_author_independence(engine, db, task_run_seed, author_cli):
    profile(engine, "claude")
    profile(engine, "codex")
    with engine.begin() as conn:
        p, r, run, task = scoped(conn, task_run_seed)
        approval = dict(row(conn, t.approval)._mapping)
        conn.execute(text("DELETE FROM approval"))
        conn.execute(
            insert(t.approval).values(
                approval | gate_scope(conn, REGISTRY, row(conn, t.plan), ("claude", "codex"))
            )
        )
        account(conn)
        account(conn, "codex")
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.provider == ("openai" if author_cli == "claude" else "anthropic"))
            .values(enabled=False)
        )
        author = routed(conn, p, run)
        assert isinstance(author, Lease)
        assert conn.scalar(select(t.attempt.c.cli).where(t.attempt.c.id == author.attempt_id)) == author_cli
        finish(conn, author)
        conn.execute(update(t.runtime_account).values(enabled=True))
        reviewer = next(
            stage
            for stage in REGISTRY.workflows["feature"].final.stages
            if REGISTRY.stages[stage].role == "reviewer"
        )
        from aegisflow.api.decisions import request_steps

        current = row(conn, t.request)
        index = next(
            i for i, step in enumerate(request_steps(conn, REGISTRY, current)) if step.stage_id == reviewer
        )
        review_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=review_id,
                stage_id=reviewer,
                scope="request",
                revision=1,
                status="queued",
                step_index=index,
            )
        )
        result = routed(conn, p, review_id)
        assert isinstance(result, Lease)
        choice = conn.execute(
            select(t.manager_decision).where(t.manager_decision.c.attempt_id == result.attempt_id)
        ).one()
        assert choice.after["cli"] == "claude"
        assert choice.after["independence"] == ("same" if author_cli == "claude" else "different")


@pytest.mark.parametrize("outcome", ["carry", "replan"])
def test_base_change_keeps_scope_only_without_overlap(engine, db, task_run_seed, outcome):
    from aegisflow.api.decisions import request_steps
    from aegisflow.delivery.carryover import BaseDecision
    from aegisflow.orchestration.base_change import apply_base_change

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, task = scoped(conn, task_run_seed)
        account(conn)
        before = row(conn, t.approval)
        request = row(conn, t.request)
        final = len(request_steps(conn, REGISTRY, request)) - len(REGISTRY.workflows["feature"].final.stages)
        conn.execute(update(t.request).values(base_sha="a" * 40, cursor=final))
        request = row(conn, t.request)
        assert apply_base_change(
            conn,
            REGISTRY,
            r,
            from_base="a" * 40,
            to_base="b" * 40,
            assessed=request,
            plan_version=1,
            decision=BaseDecision(
                outcome=outcome,
                reason=None if outcome == "carry" else "overlap",
                changed_paths=("README.md",),
                overlap=() if outcome == "carry" else ("README.md",),
                patch_applies=True,
            ),
            now=NOW,
        )
        approval = row(conn, t.approval)
        assert (approval.scope_digest, approval.enabled_clis) == (before.scope_digest, before.enabled_clis)
        if outcome == "carry":
            assert approval.active
            # Bước cũ trước final vẫn được claim với carryover đã xác minh.
            result = routed(conn, p, run)
            assert isinstance(result, Lease)
        else:
            assert not approval.active
            assert isinstance(routed(conn, p, run), NotClaimed)
            assert (
                conn.scalar(
                    select(func.count()).select_from(t.attempt).where(t.attempt.c.stage_run_id == run)
                )
                == 0
            )


def test_registry_version_alone_keeps_approval(engine, db, task_run_seed, monkeypatch):
    from aegisflow.orchestration import claim as module

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        account(conn)
        monkeypatch.setattr(module, "_REGISTRY", REGISTRY.model_copy(update={"digest": "f" * 64}))
        assert isinstance(routed(conn, p, run), Lease)


def test_due_wait_redelivers_and_execute_preserves_pinned_cli(engine, db, llm_seed, tmp_path):
    from types import SimpleNamespace

    from aegisflow.api.blobs import BlobStore
    from aegisflow.orchestration.execute import _forget_cli, run_stage
    from aegisflow.orchestration.relay import redeliver

    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(days=365))

    class NoCall:
        def run(self, stage_input, output_dir, stop):
            raise AssertionError("adapter_called")

    assert run_stage(engine, BlobStore(tmp_path), NoCall(), REGISTRY, policy(), p, run, "worker") == "quota"
    assert redeliver(engine, REGISTRY) == 0
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).values(not_before=NOW - timedelta(days=365)))
        conn.execute(update(t.runtime_account).values(quota_exhausted_at=None, next_try_at=None))
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 0
    with engine.begin() as conn:
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
    _forget_cli(engine, result, SimpleNamespace(receipts=(SimpleNamespace(provider="simulated"),)))
    with engine.connect() as conn:
        assert row(conn, t.attempt).cli == "claude"


def test_unknown_wait_defaults_and_quota_cli_pin(engine, db, llm_seed):
    profile(engine, "claude")
    profile(engine, "codex")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        identity = account(conn)
        other = account(conn, "codex", quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
        current = row(conn, t.stage_run)
        conn.execute(
            insert(t.logical_step_account).values(
                project_id=p,
                request_id=r,
                plan_version=0,
                step_index=current.step_index,
                stage_id=current.stage_id,
                pinned_cli="claude",
                pinned_account_id=identity,
            )
        )
        conn.execute(
            insert(t.logical_step_account_tried).values(
                project_id=p,
                request_id=r,
                plan_version=0,
                step_index=current.step_index,
                round_no=1,
                account_id=identity,
            )
        )
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed) and result.reason == "quota"
        assert row(conn, t.stage_run).not_before == NOW + timedelta(minutes=30)
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == other)
            .values(quota_exhausted_at=None, next_try_at=None)
        )
        conn.execute(update(t.stage_run).values(not_before=None))
        assert routed(conn, p, run) == result
        assert conn.scalar(select(func.count()).select_from(t.attempt)) == 0


def test_no_account_and_missing_model_refuse(engine, db, llm_seed):
    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed) and result.reason == "no_account"
        assert row(conn, t.manager_decision).after["skipped"][0] == ["claude", "no_account"]
    p, r, run = llm_seed()
    with engine.begin() as conn:
        account(conn)
        result = claim(conn, p, run, "worker", policy=EnginePolicy(select_accounts=True), now=NOW)
        assert isinstance(result, NotClaimed) and result.reason == "model_missing"
        assert conn.scalar(select(func.count()).select_from(t.attempt)) == 0
        assert conn.scalar(select(func.count()).select_from(t.reservation)) == 0


def test_before_plan_uses_newly_enabled_codex(engine, db, llm_seed):
    profile(engine, "codex")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        identity = account(conn, "codex")
        result = routed(conn, p, run)
        assert isinstance(result, Lease)
        assert row(conn, t.attempt).account_id == identity


def test_switch_off_simulation_has_no_route(engine, db, llm_seed):
    from types import SimpleNamespace

    from aegisflow.orchestration.execute import _forget_cli

    p, r, run = llm_seed()
    with engine.begin() as conn:
        result = claim(conn, p, run, "worker", policy=EnginePolicy(), now=NOW)
        assert isinstance(result, Lease)
        attempt = row(conn, t.attempt)
        assert (
            attempt.model,
            attempt.account_id,
            attempt.account_epoch,
            attempt.route_reason,
            attempt.route_rule_version,
        ) == (None,) * 5
        for table in (t.logical_step_account, t.manager_decision):
            assert conn.scalar(select(func.count()).select_from(table)) == 0
    _forget_cli(engine, result, SimpleNamespace(receipts=(SimpleNamespace(provider="simulated"),)))
    with engine.connect() as conn:
        assert row(conn, t.attempt).cli is None


def test_retry_updates_pinned_account_within_cli(engine, db, llm_seed):
    profile(engine, "claude")
    profile(engine, "codex")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        first_account = account(conn, position=0)
        second_account = account(conn, position=1)
        account(conn, "codex")
        first = routed(conn, p, run)
        assert isinstance(first, Lease)
        assert row(conn, t.logical_step_account).pinned_account_id == first_account
        finish(conn, first, failed=True)
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == first_account)
            .values(quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(status="queued"))
        second = routed(conn, p, run)
        assert isinstance(second, Lease)
        pinned = row(conn, t.logical_step_account)
        assert (pinned.pinned_cli, pinned.pinned_account_id) == ("claude", second_account)
        choice = conn.execute(
            select(t.manager_decision).where(t.manager_decision.c.attempt_id == second.attempt_id)
        ).one()
        assert choice.after["skipped"] == [[first_account, "quota"]]


@pytest.mark.parametrize("error", ["quota", "timeout", "crash", "auth"])
def test_operational_failure_does_not_raise_model_tier(engine, db, task_run_seed, error):
    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        payload = row(conn, t.plan).payload
        for item in payload["tasks"]:
            item["risk"] = "low"
        conn.execute(update(t.plan).values(payload=payload))
        account(conn)
        first = routed(conn, p, run)
        assert isinstance(first, Lease)
        finish(conn, first, failed=True)
        conn.execute(update(t.attempt).where(t.attempt.c.id == first.attempt_id).values(error_kind=error))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(status="queued"))
        second = routed(conn, p, run)
        assert isinstance(second, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == second.attempt_id)) == "cheap"


def test_route_decision_has_no_guardrail_rule(engine, db, llm_seed):
    profile(engine, "claude")
    p, _, run = llm_seed()
    with engine.begin() as conn:
        account(conn)
        assert isinstance(routed(conn, p, run), Lease)
        decision = row(conn, t.manager_decision)
        assert decision.rule is None
        assert decision.after["rule_version"] is not None


def test_superseded_work_failure_keeps_repair_after_quota(engine, db, task_run_seed):
    profile(engine, "claude")
    with engine.begin() as conn:
        p, _, run, _ = scoped(conn, task_run_seed)
        plan = row(conn, t.plan)
        payload = plan.payload
        for item in payload["tasks"]:
            item["risk"] = "low"
        conn.execute(update(t.plan).values(payload=payload))
        account(conn)
        first = routed(conn, p, run)
        assert isinstance(first, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == first.attempt_id)) == "cheap"
        finish(conn, first, failed=True)
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(reason="superseded"))
        old = dict(conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()._mapping)
        old.pop("seq")
        new_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                old | {"id": new_id, "status": "queued", "reason": None, "run_no": old["run_no"] + 1}
            )
        )
        second = routed(conn, p, new_id)
        assert isinstance(second, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == second.attempt_id)) == "strong"
        finish(conn, second, failed=True)
        conn.execute(update(t.attempt).where(t.attempt.c.id == second.attempt_id).values(error_kind="quota"))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == new_id).values(status="queued"))
        third = routed(conn, p, new_id)
        assert isinstance(third, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == third.attempt_id)) == "strong"


def test_raised_epoch_keeps_the_approval(engine, db, task_run_seed):
    """Bị chặn rồi chạy tiếp làm epoch tăng; duyệt Plan vẫn còn hiệu lực."""
    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        account(conn)
        conn.execute(update(t.request).values(policy_epoch=5))
        result = routed(conn, p, run)
        assert isinstance(result, Lease) and result.policy_epoch == 5


def test_budget_block_resume_fences_old_lease(engine, db, task_run_seed):
    from aegisflow.api.decisions import change
    from aegisflow.orchestration.claim import fence
    from aegisflow.orchestration.schedule import block_request

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        account(conn)
        first = routed(conn, p, run)
        assert isinstance(first, Lease)
        block_request(conn, row(conn, t.request), "budget", NOW)
        blocked = row(conn, t.request)
        assert blocked.policy_epoch == first.policy_epoch + 1
        change(
            conn,
            t.request,
            blocked,
            status=blocked.previous_status,
            blocked_reason=None,
            previous_status=None,
        )
        old = dict(conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()._mapping)
        old.pop("seq")
        new_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                old | {"id": new_id, "status": "queued", "reason": None, "run_no": old["run_no"] + 1}
            )
        )
        second = routed(conn, p, new_id)
        assert isinstance(second, Lease)
        assert second.policy_epoch == blocked.policy_epoch
        assert fence(conn, first, now=NOW) is None
        assert fence(conn, second, now=NOW) is not None


def test_review_failure_raises_only_named_task_model(engine, db, task_run_seed):
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.api.artifacts import PreparedArtifact
    from aegisflow.api.decisions import request_steps
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import finish_failure
    from tests.api.conftest import artifact_row

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, target_run, target = scoped(conn, task_run_seed)
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == task_run_seed.source).values(status="succeeded")
        )
        source_attempt = conn.scalar(
            select(t.attempt.c.id).where(t.attempt.c.stage_run_id == task_run_seed.source)
        )
        for kind in ("acceptance", "context_pack"):
            conn.execute(
                insert(t.artifact).values(**artifact_row(p, r, task_run_seed.source, source_attempt, kind))
            )
        plan = row(conn, t.plan)
        payload = plan.payload
        for item in payload["tasks"]:
            item["risk"] = "low"
        conn.execute(update(t.plan).values(payload=payload))
        conn.execute(update(t.task).where(t.task.c.key == "DEP").values(key="TASK-001"))
        conn.execute(update(t.task).where(t.task.c.key == "TARGET").values(key="TASK-002"))
        for item in payload["tasks"]:
            item["key"] = "TASK-001" if item["key"] == "DEP" else "TASK-002"
            item["depends_on"] = ["TASK-001"] if item["depends_on"] else []
        conn.execute(update(t.plan).values(payload=payload))
        approval = dict(row(conn, t.approval)._mapping)
        conn.execute(text("DELETE FROM approval"))
        conn.execute(
            insert(t.approval).values(approval | gate_scope(conn, REGISTRY, row(conn, t.plan), ("claude",)))
        )
        account(conn)
        request = row(conn, t.request)
        steps = request_steps(conn, REGISTRY, request)
        dep = conn.execute(select(t.task).where(t.task.c.key == "TASK-001")).one()
        template = dict(
            conn.execute(select(t.stage_run).where(t.stage_run.c.id == target_run)).one()._mapping
        )
        template.pop("seq")
        dep_index = next(
            i for i, s in enumerate(steps) if s.stage_id == template["stage_id"] and s.task_key == dep.key
        )
        dep_run = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(template | {"id": dep_run, "task_id": dep.id, "step_index": dep_index})
        )
        for run in (dep_run, target_run):
            lease = routed(conn, p, run)
            assert isinstance(lease, Lease)
            assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == lease.attempt_id)) == "cheap"
            finish(conn, lease)
        conn.execute(update(t.task).values(status="completed"))
        reviewer = next(
            s for s in REGISTRY.workflows["feature"].final.stages if REGISTRY.stages[s].role == "reviewer"
        )
        review_index = next(i for i, s in enumerate(steps) if s.stage_id == reviewer)
        review_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=review_id,
                stage_id=reviewer,
                scope="request",
                revision=1,
                status="queued",
                step_index=review_index,
                plan_version=1,
            )
        )
        conn.execute(update(t.request).values(cursor=review_index))
        review = routed(conn, p, review_id)
        assert isinstance(review, Lease)
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == review.attempt_id)
            .values(ended_at=NOW, holds_write=False, error_kind="review_changes")
        )
        report = SimpleNamespace(
            ref=SimpleNamespace(kind="review"),
            content={
                "verdict": "changes",
                "must_fix": [{"task_key": dep.key, "file": "README.md", "problem": "Issue", "fix": "Fix"}],
                "follow_up": [],
            },
        )
        request = row(conn, t.request)
        review_run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == review_id)).one()
        outcome = finish_failure(
            conn,
            review,
            request,
            review_run,
            ErrorKind.REVIEW_CHANGES,
            registry=REGISTRY,
            policy=policy(),
            at=NOW,
            reports=(cast(PreparedArtifact, report),),
        )
        assert outcome.action == "route" and len(outcome.next_run_ids) == 1
        named = routed(conn, p, outcome.next_run_ids[0])
        assert isinstance(named, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == named.attempt_id)) == "strong"
        finish(conn, named)
        conn.execute(update(t.task).where(t.task.c.id == dep.id).values(status="completed"))
        old = dict(conn.execute(select(t.stage_run).where(t.stage_run.c.id == target_run)).one()._mapping)
        old.pop("seq")
        other_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                old | {"id": other_id, "status": "queued", "reason": None, "run_no": old["run_no"] + 1}
            )
        )
        other = routed(conn, p, other_id)
        assert isinstance(other, Lease)
        assert conn.scalar(select(t.attempt.c.model).where(t.attempt.c.id == other.attempt_id)) == "cheap"


@pytest.mark.parametrize("case", ["first", "disabled", "exhausted", "busy", "none"])
def test_runtime_route_matches_planner_claim(case, client, app, signed_in, engine, db, llm_seed):
    from aegisflow.orchestration.selector import settings_model_defaults

    profile(engine, "claude")
    marker = "private" + "-credential-marker"
    app.state.settings = app.state.settings.model_copy(
        update={"execution": "claude", "claude_account": marker}
    )
    p, _, run = llm_seed()
    busy_run = llm_seed(project=p)[2] if case == "busy" else None
    now = datetime.now(UTC)
    first = second = None
    with engine.begin() as conn:
        if case != "none":
            first = account(conn, position=1, max_parallel=1 if case == "busy" else 2)
            if case == "disabled":
                conn.execute(
                    update(t.runtime_account).where(t.runtime_account.c.id == first).values(enabled=False)
                )
            if case == "exhausted":
                conn.execute(
                    update(t.runtime_account)
                    .where(t.runtime_account.c.id == first)
                    .values(quota_exhausted_at=now, next_try_at=now + timedelta(hours=1))
                )
            if case in ("disabled", "exhausted"):
                second = account(conn, position=2)
            conn.execute(
                update(t.runtime_account_model)
                .values(model=app.state.settings.claude_model_strong)
                .where(t.runtime_account_model.c.model == "strong")
            )
    if busy_run is not None:
        with engine.begin() as conn:
            busy_claim = claim(
                conn,
                p,
                busy_run,
                "worker",
                policy=EnginePolicy(
                    select_accounts=True, model_defaults=settings_model_defaults(app.state.settings)
                ),
            )
            assert isinstance(busy_claim, Lease)
    stage = next(k for k, s in REGISTRY.stages.items() if s.kind == "llm" and s.role == "planner")
    response = client.get("/api/v1/runtime")
    assert marker not in response.text
    route = next(r for r in response.json()["routes"] if r["id"] == stage)
    choice = next(r for r in response.json()["roles"] if r["role"] == "planner")["choices"][0]
    with engine.begin() as conn:
        from aegisflow.orchestration.claim_route import preview
        from aegisflow.orchestration.selector import Chosen, Wait

        run_row = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()
        request_row = conn.execute(select(t.request).where(t.request.c.id == run_row.request_id)).one()
        expected = preview(
            conn,
            REGISTRY,
            EnginePolicy(select_accounts=True, model_defaults=settings_model_defaults(app.state.settings)),
            request_row,
            run_row,
            datetime.now(UTC),
        )
        assert choice["reason"] == expected.reason
        assert choice["cli"] == (expected.cli if isinstance(expected, (Chosen, Wait)) else None)
        assert (choice["account"]["id"] if choice["account"] else None) == (
            expected.account_id if isinstance(expected, (Chosen, Wait)) else None
        )
        assert choice["model"] == (expected.model if isinstance(expected, Chosen) else None)
        result = claim(
            conn,
            p,
            run,
            "worker",
            policy=EnginePolicy(
                select_accounts=True, model_defaults=settings_model_defaults(app.state.settings)
            ),
        )
        if case in ("first", "disabled", "exhausted"):
            assert isinstance(result, Lease)
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run)).one()
            assert attempt.account_id == (first if case == "first" else second)
            assert route["cli"] == attempt.cli
            assert route["account"]["id"] == attempt.account_id
        else:
            assert isinstance(result, NotClaimed)
            assert route["account"] is None


@pytest.mark.parametrize("case", ["free", "exhausted", "codex_after_approval"])
def test_plan_row_matches_first_claim(case, client, app, signed_in, engine, db, task_run_seed, owner):
    from aegisflow.orchestration.selector import settings_model_defaults

    profile(engine, "claude")
    app.state.settings = app.state.settings.model_copy(
        update={
            "execution": "claude",
            "claude_model_cheap": "cheap",
            "claude_model_strong": "strong",
            "codex_model_cheap": "cheap",
            "codex_model_strong": "strong",
        }
    )
    now = datetime.now(UTC)
    with engine.begin() as conn:
        p, r, run, _ = scoped(conn, task_run_seed)
        for old, new in (("DEP", "TASK-001"), ("TARGET", "TASK-002")):
            conn.execute(update(t.task).where(t.task.c.request_id == r, t.task.c.key == old).values(key=new))
        plan = row(conn, t.plan)
        payload = dict(plan.payload)
        payload["tasks"] = [
            {"key": "TASK-001", "depends_on": []},
            {"key": "TASK-002", "depends_on": ["TASK-001"]},
        ]
        conn.execute(update(t.plan).where(t.plan.c.request_id == r).values(payload=payload))
        approval = dict(row(conn, t.approval)._mapping)
        conn.execute(text("DELETE FROM approval"))
        conn.execute(
            insert(t.approval).values(approval | gate_scope(conn, REGISTRY, row(conn, t.plan), ("claude",)))
        )
        conn.execute(insert(t.project_member).values(project_id=p, actor_id=owner))
        values: dict[str, Any] = (
            {"quota_exhausted_at": now, "next_try_at": now + timedelta(hours=1)} if case != "free" else {}
        )
        account(conn, **values)
        conn.execute(
            update(t.runtime_account_model)
            .where(t.runtime_account_model.c.model == "cheap")
            .values(model=app.state.settings.claude_model_cheap)
        )
        conn.execute(
            update(t.runtime_account_model)
            .where(t.runtime_account_model.c.model == "strong")
            .values(model=app.state.settings.claude_model_strong)
        )
    if case == "codex_after_approval":
        profile(engine, "codex")
        with engine.begin() as conn:
            account(conn, "codex")
            conn.execute(
                update(t.runtime_account_model)
                .where(t.runtime_account_model.c.model == "cheap")
                .values(model=app.state.settings.codex_model_cheap)
            )
            conn.execute(
                update(t.runtime_account_model)
                .where(t.runtime_account_model.c.model == "strong")
                .values(model=app.state.settings.codex_model_strong)
            )
    response = client.get(f"/api/v1/projects/{p}/requests/{r}")
    assert response.status_code == 200
    runtime = next(g for g in response.json()["gates"] if g["gate"] == "plan")["runtime"]
    with engine.begin() as conn:
        result = claim(
            conn,
            p,
            run,
            "worker",
            policy=EnginePolicy(
                select_accounts=True, model_defaults=settings_model_defaults(app.state.settings)
            ),
        )
        assert runtime["available"] == isinstance(result, Lease)
        if isinstance(result, Lease):
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == result.attempt_id)).one()
            assert runtime["cli"] == attempt.cli
        else:
            assert isinstance(result, NotClaimed)
            assert runtime["cli"] == "claude"


def test_account_added_after_locks_waits_for_next_claim(engine, db, llm_seed, monkeypatch):
    from aegisflow.orchestration import claim_route

    profile(engine, "claude")
    p, _, run_id = llm_seed()
    with engine.begin() as conn:
        locked = account(conn, position=2)
    original = claim_route.load_facts
    calls = 0

    def insert_after_lock(conn, at):
        nonlocal calls
        calls += 1
        if calls == 1:
            with engine.begin() as other:
                account(other, position=1)
        return original(conn, at)

    monkeypatch.setattr(claim_route, "load_facts", insert_after_lock)
    with engine.begin() as conn:
        result = routed(conn, p, run_id)
        assert isinstance(result, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == result.attempt_id)).one()
        assert attempt.account_id == locked
    assert calls == 1


def test_parallel_claims_never_exceed_account_limit(engine, db, llm_seed):
    profile(engine, "claude")
    seeds = tuple(llm_seed() for _ in range(3))
    with engine.begin() as conn:
        identity = account(conn, max_parallel=2)
    barrier = Barrier(3, timeout=10)

    def race(seed):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return routed(conn, seed[0], seed[2])

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = tuple(pool.map(race, seeds))
    assert sum(isinstance(result, Lease) for result in results) == 2
    assert next(result.reason for result in results if isinstance(result, NotClaimed)) == "busy"
    with engine.connect() as conn:
        from aegisflow.orchestration.selector import running_account_counts

        assert dict(conn.execute(running_account_counts()).all()) == {identity: 2}
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt)).first()
        assert attempt is not None
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=attempt.project_id,
                attempt_id=attempt.id,
                account_id=identity,
                profile_id="claude-linux",
                account_epoch=1,
                container_name="test-count",
            )
        )
        assert dict(conn.execute(running_account_counts()).all()) == {identity: 2}
