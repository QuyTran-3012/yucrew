"""Từ chối route thật qua worker, tài khoản và lượt thử bền trong PostgreSQL."""

# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Literal, cast

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.orchestration import execute
from aegisflow.orchestration.claim import Lease, claim
from aegisflow.orchestration.quota_wait import wake_ready
from aegisflow.runtime.refusal import Refusal
from tests.orchestration.conftest import REGISTRY, expanded_stage
from tests.orchestration.test_claim_route import account, llm_seed, policy, profile  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401


def rows(engine, table):
    with engine.connect() as conn:
        return conn.execute(select(table)).all()


class Adapter:
    def __init__(self, engine, kind="quota", reset=None, before_result=None):
        self.engine, self.kind, self.reset, self.before_result = engine, kind, reset, before_result
        self.seen = []

    def run(self, stage_input, output_dir, stop):
        data = stage_input
        self.seen.append(data)
        route = data.route
        with self.engine.begin() as conn:
            conn.execute(
                insert(t.runtime_attempt).values(
                    project_id=data.project_id,
                    attempt_id=data.attempt_id,
                    profile_id=route.cli + "-linux",
                    account_id=route.account_id,
                    account_epoch=route.account_epoch,
                    container_name=data.attempt_id,
                    extinction="confirmed",
                    closed_at=datetime.now(UTC),
                )
            )
        if self.before_result is not None:
            self.before_result(data)
        if self.kind == "success":
            from aegisflow.execution.fake_adapter import FakeAdapter

            return FakeAdapter(REGISTRY).run(data, output_dir, stop)
        kind = "model" if self.kind == "model_not_allowed" else self.kind
        return StageResult(
            error_kind=ErrorKind.AUTH
            if kind == "auth"
            else ErrorKind.QUOTA
            if kind in ("quota", "rate_limit")
            else ErrorKind.CRASH,
            refusal=Refusal(
                kind=cast(Literal["quota", "rate_limit", "auth", "model", "unknown"], kind),
                source="claude_auth" if kind == "auth" else "claude_rate_limit",
            ).model_copy(update={"resets_at": self.reset}),
            receipts=(
                UsageRecord(
                    provider="anthropic" if route.cli == "claude" else "openai",
                    adapter_namespace="fake",
                    adapter_call_key=data.attempt_id,
                    input_total=10,
                    output_total=2,
                ),
            ),
            usage_complete=True,
        )


def run(engine, case, adapter):
    p, _, stage, store = case
    return execute.run_stage(engine, store, adapter, REGISTRY, policy(), p, stage.id, "worker")


@pytest.mark.parametrize("kind", ["quota", "rate_limit", "auth", "model_not_allowed"])
def test_refusal_switches_same_cli_and_books_usage(engine, db, model_case, kind):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn, position=1)
        b = account(conn, position=2)
    adapter = Adapter(engine, kind)
    run(engine, case, adapter)
    run(engine, case, adapter)
    assert [x.route.account_id for x in adapter.seen] == [a, b]
    assert rows(engine, t.request)[0].status == "planning"
    attempts = {x.id: x.account_id for x in rows(engine, t.attempt)}
    booked = [
        attempts[u.attempt_id]
        for u in rows(engine, t.usage_record)
        if u.attempt_id in {x.attempt_id for x in adapter.seen}
    ]
    assert sorted(booked) == sorted([a, b])
    marks = {x.id: x for x in rows(engine, t.runtime_account)}
    assert (marks[a].quota_exhausted_at is not None) == (kind == "quota")
    assert (marks[a].needs_signin_at is not None) == (kind == "auth")
    assert all(x.consumed_by_decision_id for x in rows(engine, t.attempt_quota_outcome))
    assert len([x for x in rows(engine, t.retry_grant) if x.cause == "quota"]) == 2
    if kind == "model_not_allowed":
        assert all(
            x.status == "not_allowed" and x.source == "run"
            for x in rows(engine, t.runtime_account_model)
            if x.model == adapter.seen[0].route.model
        )
        assert run(engine, case, adapter) == "model_not_allowed"
        assert len(adapter.seen) == 2
        assert rows(engine, t.request)[0].blocked_reason == "model_not_allowed"
    events = [x for x in rows(engine, t.event) if x.type == "stage.account_switched"]
    assert len(events) == 1
    assert events[0].payload == {
        "requestId": case[1],
        "runId": case[2].id,
        "attemptId": adapter.seen[1].attempt_id,
        "from": a,
        "to": b,
        "cli": "claude",
        "reason": kind,
    }


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_exhausted_cli_waits_never_calls_other_cli(engine, db, model_case, cli):
    profile(engine, cli)
    case = model_case()
    with engine.begin() as conn:
        a = account(conn, cli)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    other = "codex" if cli == "claude" else "claude"
    profile(engine, other)
    with engine.begin() as conn:
        account(conn, other)
    assert run(engine, case, adapter) == "quota"
    assert [x.route.account_id for x in adapter.seen] == [a]
    waiting = next(x for x in rows(engine, t.stage_run) if x.id == case[2].id)
    assert waiting.status == "queued" and waiting.reason == "quota"
    assert waiting.not_before > datetime.now(UTC)
    step = rows(engine, t.logical_step_account)[0]
    assert step.waiting_since is not None and step.pinned_cli == cli and step.round_no == 1
    assert rows(engine, t.request)[0].status == "planning"


@pytest.mark.parametrize(("cli", "other"), [("claude", "codex"), ("codex", "claude")])
def test_auto_switch_setting_is_scoped_to_its_cli(engine, db, model_case, cli, other):
    profile(engine, cli)
    case = model_case()
    with engine.begin() as conn:
        first = account(conn, cli, position=1)
        second = account(conn, cli, position=2)
        conn.execute(insert(t.runtime_cli_settings).values(cli=other, auto_switch=False))
    adapter = Adapter(engine)
    run(engine, case, adapter)
    run(engine, case, adapter)
    assert [item.route.account_id for item in adapter.seen] == [first, second]


def test_switch_off_waits_for_its_account_reset_and_wakes_automatically(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        first = account(conn, position=1)
        second = account(conn, position=2)
        conn.execute(insert(t.runtime_cli_settings).values(cli="claude", auto_switch=False))
    adapter = Adapter(engine)
    run(engine, case, adapter)
    assert run(engine, case, adapter) == "quota"
    assert [item.route.account_id for item in adapter.seen] == [first]

    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == first)
            .values(next_try_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    adapter.kind = "success"
    assert wake_ready(engine, REGISTRY, policy()) == 1
    assert run(engine, case, adapter) == "accepted"
    assert [item.route.account_id for item in adapter.seen] == [first, first]
    assert second not in [item.route.account_id for item in adapter.seen]


def test_switch_off_quota_wait_names_the_cli_in_request_view(
    engine, db, model_case, client, signed_in, member_project
):
    profile(engine, "claude")
    case = model_case(member_project("quota switch view"))
    with engine.begin() as conn:
        first = account(conn, position=1)
        account(conn, position=2)
        conn.execute(insert(t.runtime_cli_settings).values(cli="claude", auto_switch=False))
    adapter = Adapter(engine)
    run(engine, case, adapter)
    assert run(engine, case, adapter) == "quota"
    assert [item.route.account_id for item in adapter.seen] == [first]

    response = client.get(f"/api/v1/projects/{case[0]}/requests/{case[1]}", headers=signed_in)
    assert response.status_code == 200
    wait = response.json()["request"]["quotaWait"]
    assert wait["cli"] == "claude" and wait["nextTryAt"] is not None


@pytest.mark.parametrize("toggle_point", ["running", "waiting"])
def test_auto_switch_off_during_run_or_wait_then_on_switches_while_waiting(
    engine, db, model_case, toggle_point
):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        first = account(conn, position=1)
        second = account(conn, position=2)
    started, release = Event(), Event()

    def hold(_data):
        started.set()
        assert release.wait(10)

    adapter = Adapter(engine, before_result=hold if toggle_point == "running" else None)
    if toggle_point == "running":
        worker = Thread(target=run, args=(engine, case, adapter))
        worker.start()
        assert started.wait(10)
        with engine.begin() as conn:
            conn.execute(insert(t.runtime_cli_settings).values(cli="claude", auto_switch=False))
        release.set()
        worker.join(10)
        assert not worker.is_alive()
    else:
        run(engine, case, adapter)
        with engine.begin() as conn:
            conn.execute(insert(t.runtime_cli_settings).values(cli="claude", auto_switch=False))

    assert run(engine, case, adapter) == "quota"
    assert [item.route.account_id for item in adapter.seen] == [first]

    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_cli_settings)
            .where(t.runtime_cli_settings.c.cli == "claude")
            .values(auto_switch=True)
        )
    adapter.kind = "success"
    assert wake_ready(engine, REGISTRY, policy()) == 1
    assert run(engine, case, adapter) == "accepted"
    assert [item.route.account_id for item in adapter.seen] == [first, second]


@pytest.mark.parametrize("reset", ["past", "far", "naive", "trusted"])
def test_reset_schedule_is_bounded(engine, db, model_case, reset):
    profile(engine, "claude")
    case = model_case()
    now = datetime.now(UTC)
    values = {
        "past": now - timedelta(seconds=1),
        "far": now + timedelta(days=9),
        "naive": now.replace(tzinfo=None),
        "trusted": now + timedelta(hours=2),
    }
    with engine.begin() as conn:
        account(conn)
    run(engine, case, Adapter(engine, reset=values[reset]))
    mark = rows(engine, t.runtime_account)[0]
    assert mark.quota_reset_at == (values[reset] if reset == "trusted" else None)
    assert mark.next_try_at == (
        values[reset] + timedelta(seconds=60)
        if reset == "trusted"
        else mark.quota_exhausted_at + timedelta(minutes=30)
    )


def test_total_limit_blocks_instead_of_failing(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == case[1])
            .values(extra_attempts=REGISTRY.workflows["small-change"].max_extra_attempts_per_request)
        )
    run(engine, case, Adapter(engine))
    request = rows(engine, t.request)[0]
    assert request.status == "blocked" and request.blocked_reason == "quota"
    assert not rows(engine, t.retry_grant)
    assert rows(engine, t.attempt_quota_outcome)[0].consumed_by_decision_id is not None


def test_unknown_does_not_mark_or_switch(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)
        account(conn)
    adapter = Adapter(engine, "unknown")
    run(engine, case, adapter)
    run(engine, case, adapter)
    assert len(adapter.seen) == 1
    assert all(
        x.quota_exhausted_at is None and x.needs_signin_at is None for x in rows(engine, t.runtime_account)
    )
    assert not rows(engine, t.retry_grant)


@pytest.mark.parametrize("status", ["paused", "cancelled"])
def test_pause_cancel_before_next_claim_win(engine, db, model_case, status):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)
        account(conn)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == case[1]).values(status=status))
    run(engine, case, adapter)
    assert len(adapter.seen) == 1
    assert rows(engine, t.request)[0].status == status


def test_epoch_changed_does_not_mark_new_credentials(engine, db, model_case, monkeypatch):
    from aegisflow.orchestration.quota_outcome import record_refusal

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn)

    def replaced(*args, **kwargs):
        record_refusal(*args, **kwargs)
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == a)
                .values(epoch=t.runtime_account.c.epoch + 1)
            )

    monkeypatch.setattr(execute, "record_refusal", replaced)
    run(engine, case, Adapter(engine))
    assert rows(engine, t.runtime_account)[0].quota_exhausted_at is None
    assert rows(engine, t.logical_step_account_tried)[0].account_id == a


def test_consumed_once_same_transaction(engine, db, model_case):
    from aegisflow.orchestration.quota_wait import settle_refusal

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    data = adapter.seen[0]
    with engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case[1]).with_for_update()).one()
        stage = conn.execute(
            select(t.stage_run).where(t.stage_run.c.id == data.run_id).with_for_update()
        ).one()
        attempt = conn.execute(
            select(t.attempt).where(t.attempt.c.id == data.attempt_id).with_for_update()
        ).one()
        lease = Lease(
            project_id=data.project_id,
            request_id=data.request_id,
            run_id=data.run_id,
            attempt_id=data.attempt_id,
            generation=data.generation,
            policy_epoch=data.policy_epoch,
            expires_at=attempt.lease_expires_at,
        )
        assert (
            settle_refusal(conn, lease, request, stage, attempt, registry=REGISTRY, at=datetime.now(UTC))
            is None
        )
    assert len(rows(engine, t.retry_grant)) == 1
    assert rows(engine, t.logical_step_account)[0].quota_retries == 1


def test_tried_list_survives_retry_new_run(engine, db, model_case):
    from uuid import uuid4

    from aegisflow.orchestration.attempts import Grant, authorize_extra_attempt, use_grant

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn, position=1)
        b = account(conn, position=2)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    with engine.begin() as conn:
        # Mô phỏng lệnh owner dùng cùng cổng cấp lượt và tạo run như Retry.
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(quota_exhausted_at=None, quota_reset_at=None, next_try_at=None)
        )
        request = conn.execute(select(t.request).where(t.request.c.id == case[1]).with_for_update()).one()
        old = conn.execute(select(t.stage_run).where(t.stage_run.c.id == case[2].id)).one()
        grant = authorize_extra_attempt(conn, request, old.id, "owner", registry=REGISTRY, event_key="manual")
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == old.id).values(status="failed"))
        new_id = uuid4().hex
        values = dict(old._mapping) | dict(id=new_id, status="queued", run_no=old.run_no + 1, not_before=None)
        values.pop("seq")
        conn.execute(insert(t.stage_run).values(**values))
        assert isinstance(grant, Grant)
        use_grant(conn, grant, new_id)
    with engine.begin() as conn:
        lease = claim(conn, case[0], new_id, "manual", policy=policy())
        assert isinstance(lease, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert attempt.account_id == b and attempt.cli == adapter.seen[0].route.cli
    assert rows(engine, t.logical_step_account)[0].round_no == 1
    assert rows(engine, t.logical_step_account_tried)[0].account_id == a


@pytest.mark.parametrize("point", ["recorded", "settled", "committed"])
def test_crash_recovery_three_times_one_decision_grant_outbox(engine, db, model_case, monkeypatch, point):
    from contextlib import contextmanager

    from aegisflow.orchestration.recovery import ExpiredLease, Observations, recover

    class WorkerDeath(BaseException):
        pass

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn, position=1)
        b = account(conn, position=2)
    adapter = Adapter(engine)
    original_settle, original_begin = execute._settle, engine.begin
    committed = False
    original_fail = execute.fail_attempt

    def settle(*args):
        if point == "recorded":
            raise WorkerDeath()
        original_settle(*args)
        if point == "settled":
            raise WorkerDeath()

    def fail(*args, **kwargs):
        nonlocal committed
        result = original_fail(*args, **kwargs)
        committed = True
        return result

    @contextmanager
    def begin():
        with original_begin() as conn:
            yield conn
        if committed and point == "committed":
            raise WorkerDeath()

    with monkeypatch.context() as patch:
        patch.setattr(execute, "_settle", settle)
        patch.setattr(execute, "fail_attempt", fail)
        patch.setattr(engine, "begin", begin)
        with pytest.raises(WorkerDeath):
            run(engine, case, adapter)
    data = adapter.seen[0]
    attempt = next(x for x in rows(engine, t.attempt) if x.id == data.attempt_id)
    expired = ExpiredLease(
        project_id=data.project_id,
        request_id=data.request_id,
        run_id=data.run_id,
        attempt_id=data.attempt_id,
        generation=data.generation,
    )
    for _ in range(3):
        recover(
            engine,
            expired,
            lambda _: Observations(process="stopped", external="clear"),
            registry=REGISTRY,
            policy=policy(),
            now=attempt.lease_expires_at,
        )
    assert len([x for x in rows(engine, t.manager_decision) if x.cause == "quota"]) == 1
    assert len(rows(engine, t.retry_grant)) == 1
    assert rows(engine, t.retry_grant)[0].cause == "quota"
    assert rows(engine, t.request)[0].extra_attempts == 1
    ready = [
        x
        for x in rows(engine, t.outbox)
        if x.topic == "stage.ready"
        and x.payload.get("run_id") == data.run_id
        and x.payload.get("generation") == data.generation + 1
    ]
    assert len(ready) == 1
    from aegisflow.orchestration.relay import relay

    relay(engine, REGISTRY)
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo' AND queueing_lock = :key"
                ),
                {"key": f"run:{data.run_id}:{data.generation + 1}"},
            )
            == 1
        )
    run(engine, case, adapter)
    assert [x.route.account_id for x in adapter.seen] == [a, b]


@pytest.mark.parametrize("answered", [True, False])
def test_probe_answer_clears_quota_and_empty_probe_released(engine, db, model_case, answered):
    from aegisflow.execution.fake_adapter import FakeAdapter

    profile(engine, "claude")
    case = model_case()
    before = datetime.now(UTC) - timedelta(hours=2)
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=before, next_try_at=before + timedelta(minutes=30))

    class Probe(Adapter):
        def run(self, stage_input, output_dir, stop):
            data = stage_input
            refusal = super().run(data, output_dir, stop)
            if not answered:
                return StageResult(error_kind=ErrorKind.CRASH, model_called=False)
            result = FakeAdapter(REGISTRY).run(data, output_dir, stop)
            return result.model_copy(update={"receipts": refusal.receipts})

    run(engine, case, Probe(engine))
    account_row = rows(engine, t.runtime_account)[0]
    assert account_row.probe_attempt_id is None
    if answered:
        assert account_row.quota_exhausted_at is None and account_row.next_try_at is None
        assert rows(engine, t.attempt_quota_outcome)[0].kind == "available"
    else:
        assert account_row.quota_exhausted_at == before
        assert (
            datetime.now(UTC) + timedelta(minutes=29)
            < account_row.next_try_at
            < datetime.now(UTC) + timedelta(minutes=31)
        )
        assert not rows(engine, t.attempt_quota_outcome)


@pytest.mark.parametrize("reason", ["wait", "refused", "total"])
def test_learn_after_verified_merge_keeps_merged(engine, db, llm_seed, tmp_path, reason):  # noqa: F811
    from aegisflow.api.blobs import BlobStore
    from aegisflow.orchestration.commit import fail_attempt

    profile(engine, "claude")
    p, r, run_id = llm_seed()
    with engine.begin() as conn:
        a = account(conn)
        lease = claim(conn, p, run_id, "worker", policy=policy())
        assert isinstance(lease, Lease)
        # Luồng Learn đã qua gate; chỉ kiểm chốt sau merge, không dựng lại cổng trong test này.
        conn.execute(
            update(t.request)
            .where(t.request.c.id == r)
            .values(
                status="merged",
                merge={"state": "merged", "verification": "verified", "receipt": {"record_id": "fake"}},
                extra_attempts=4 if reason == "total" else 0,
            )
        )
    data = type(
        "Input",
        (),
        dict(
            project_id=p,
            request_id=r,
            run_id=run_id,
            attempt_id=lease.attempt_id,
            generation=lease.generation,
            route=type("Route", (), dict(cli="claude", account_id=a, account_epoch=1))(),
        ),
    )()
    Adapter(engine).run(data, None, None)
    from aegisflow.orchestration.quota_outcome import record_refusal

    record_refusal(engine, lease, Refusal(kind="quota", source="claude_rate_limit"))
    with engine.begin() as conn:
        result = fail_attempt(conn, lease, ErrorKind.QUOTA, registry=REGISTRY, policy=policy())
    assert rows(engine, t.request)[0].status == "merged"
    if reason == "total":
        assert result.action == "failed"
    else:
        # Dùng bước Learn thật để claim áp quy tắc sau merge.
        learn = next(
            s
            for s in REGISTRY.workflows["feature"].final.stages
            if any(o.name == "lessons" for o in REGISTRY.stages[s].outputs)
        )
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == run_id).values(stage_id=learn))
            # Không có scope Plan thì claim phải từ chối, vẫn giữ merged.
            if reason == "refused":
                conn.execute(
                    update(t.runtime_account)
                    .where(t.runtime_account.c.id == a)
                    .values(needs_signin_at=datetime.now(UTC), needs_signin_code="auth")
                )
        execute.run_stage(engine, BlobStore(tmp_path), Adapter(engine), REGISTRY, policy(), p, run_id, "next")
        assert rows(engine, t.request)[0].status == "merged"


def test_replanning_with_existing_plan_switches_account(engine, db, task_run_seed):
    from uuid import uuid4

    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.quota_outcome import record_refusal

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, _, _, _ = task_run_seed(conn)
        a = account(conn, position=1)
        b = account(conn, position=2)
        planner, step_index = expanded_stage("planner")
        run_id = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=run_id,
                stage_id=planner,
                scope="request",
                revision=1,
                status="queued",
                step_index=step_index,
            )
        )
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="planning"))
    seen = []
    for _ in range(2):
        with engine.begin() as conn:
            lease = claim(conn, p, run_id, "worker", policy=policy())
            assert isinstance(lease, Lease)
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
            seen.append(attempt.account_id)
        data = type(
            "Input",
            (),
            dict(
                project_id=p,
                attempt_id=lease.attempt_id,
                route=type(
                    "Route",
                    (),
                    dict(cli="claude", account_id=attempt.account_id, account_epoch=attempt.account_epoch),
                )(),
            ),
        )()
        Adapter(engine).run(data, None, None)
        record_refusal(engine, lease, Refusal(kind="quota", source="claude_rate_limit"))
        with engine.begin() as conn:
            assert (
                fail_attempt(conn, lease, ErrorKind.QUOTA, registry=REGISTRY, policy=policy()).action
                == "retry"
            )
    assert seen == [a, b]


def test_total_limit_fails_task(engine, db, task_run_seed):
    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.quota_outcome import record_refusal
    from tests.orchestration.test_claim_route import scoped

    profile(engine, "codex")
    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run_id, task = scoped(conn, task_run_seed)
        a = account(conn, "claude")
        conn.execute(
            update(t.request)
            .where(t.request.c.id == r)
            .values(extra_attempts=REGISTRY.workflows["feature"].max_extra_attempts_per_request)
        )
        lease = claim(conn, p, run_id, "worker", policy=policy())
        assert isinstance(lease, Lease)
    data = type(
        "Input",
        (),
        dict(
            project_id=p,
            attempt_id=lease.attempt_id,
            route=type("Route", (), dict(cli="claude", account_id=a, account_epoch=1))(),
        ),
    )()
    Adapter(engine).run(data, None, None)
    record_refusal(engine, lease, Refusal(kind="quota", source="claude_rate_limit"))
    with engine.begin() as conn:
        result = fail_attempt(conn, lease, ErrorKind.QUOTA, registry=REGISTRY, policy=policy())
        assert result.action == "blocked"
        assert conn.scalar(select(t.task.c.status).where(t.task.c.id == task)) == "failed"


@pytest.mark.parametrize("reason", ["wait", "refused", "total"])
def test_merged_learn_claim_wait_or_refusal(engine, db, task_run_seed, reason):
    from uuid import uuid4

    from aegisflow.api.decisions import request_steps
    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import scoped

    profile(engine, "claude")
    with engine.begin() as conn:
        p, r, run_id, _ = scoped(conn, task_run_seed)
        a = account(conn)
        if reason != "total":
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == a)
                .values(
                    quota_exhausted_at=datetime.now(UTC), next_try_at=datetime.now(UTC) + timedelta(hours=1)
                )
            )
        approval = dict(conn.execute(select(t.approval).where(t.approval.c.request_id == r)).one()._mapping)
        gate_run = uuid4().hex
        gate_stage = next(
            s
            for s in REGISTRY.workflows["feature"].final.stages
            if any(o.name == "merge_receipt" for o in REGISTRY.stages[s].all_outputs)
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=r,
                id=gate_run,
                stage_id=gate_stage,
                scope="request",
                status="succeeded",
                revision=1,
            )
        )
        conn.execute(
            insert(t.gate).values(
                project_id=p,
                request_id=r,
                gate_run_id=gate_run,
                kind="pr",
                target_revision=1,
                revision=1,
                digest="digest",
                blockers=[],
            )
        )
        conn.execute(
            insert(t.approval).values(approval | {"id": uuid4().hex, "gate": "pr", "gate_run_id": gate_run})
        )
        receipt = uuid4().hex
        conn.execute(
            insert(t.system_record).values(
                project_id=p,
                request_id=r,
                id=receipt,
                kind="merge_receipt",
                producer="worker",
                payload={"active": True},
            )
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == r)
            .values(
                status="merged",
                merge={"state": "merged", "verification": "verified", "receipt": {"record_id": receipt}},
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == r)).one()
        steps = request_steps(conn, REGISTRY, request)
        index = next(
            i
            for i, step in enumerate(steps)
            if any(o.name == "lessons" for o in REGISTRY.stages[step.stage_id].outputs)
        )
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run_id)
            .values(stage_id=steps[index].stage_id, step_index=index, task_id=None, scope="request")
        )
        if reason == "refused":
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == a)
                .values(needs_signin_at=datetime.now(UTC), needs_signin_code="auth")
            )
        if reason == "total":
            conn.execute(
                update(t.request)
                .where(t.request.c.id == r)
                .values(extra_attempts=REGISTRY.workflows["feature"].max_extra_attempts_per_request)
            )
        result = claim(conn, p, run_id, "worker", policy=policy())
        if reason == "total":
            assert isinstance(result, Lease)
        else:
            assert isinstance(result, NotClaimed)
        if reason != "total":
            assert isinstance(result, NotClaimed)
            assert result.reason == ("quota" if reason == "wait" else "needs_signin")
            stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
            assert stage.status == ("queued" if reason == "wait" else "failed")
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == r)) == "merged"
    if reason == "wait":
        from aegisflow.orchestration.quota_wait import try_now

        with engine.begin() as conn:
            assert try_now(conn, p, r, now=datetime.now(UTC)) == "woken"
            assert conn.scalar(select(t.request.c.status).where(t.request.c.id == r)) == "merged"
    if reason == "total":
        from aegisflow.orchestration.commit import fail_attempt
        from aegisflow.orchestration.quota_outcome import record_refusal

        assert isinstance(result, Lease)
        data = type(
            "Input",
            (),
            dict(
                project_id=p,
                attempt_id=result.attempt_id,
                route=type("Route", (), dict(cli="claude", account_id=a, account_epoch=1))(),
            ),
        )()
        Adapter(engine).run(data, None, None)
        record_refusal(engine, result, Refusal(kind="quota", source="claude_rate_limit"))
        with engine.begin() as conn:
            assert (
                fail_attempt(conn, result, ErrorKind.QUOTA, registry=REGISTRY, policy=policy()).action
                == "failed"
            )
            assert conn.scalar(select(t.request.c.status).where(t.request.c.id == r)) == "merged"


def test_only_due_probe_opens_new_round(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(quota_exhausted_at=None, next_try_at=None)
        )
    assert run(engine, case, adapter) == "quota"
    assert rows(engine, t.logical_step_account)[0].round_no == 1
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(
                quota_exhausted_at=datetime.now(UTC) - timedelta(hours=1),
                next_try_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case[2].id).values(not_before=None))
    run(engine, case, adapter)
    assert [item.route.account_id for item in adapter.seen] == [a, a]
    assert rows(engine, t.logical_step_account)[0].round_no == 2


def test_later_available_opens_new_round(engine, db, model_case):
    from aegisflow.execution.fake_adapter import FakeAdapter

    profile(engine, "claude")
    first, second = model_case(), model_case()
    with engine.begin() as conn:
        a = account(conn)
    adapter = Adapter(engine)
    run(engine, first, adapter)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(next_try_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    class Answer(Adapter):
        def run(self, stage_input, output_dir, stop):
            receipt = super().run(stage_input, output_dir, stop)
            answer = FakeAdapter(REGISTRY).run(stage_input, output_dir, stop)
            return answer.model_copy(update={"receipts": receipt.receipts})

    run(engine, second, Answer(engine))
    assert any(x.kind == "available" for x in rows(engine, t.attempt_quota_outcome))
    run(engine, first, adapter)
    assert [item.route.account_id for item in adapter.seen] == [a, a]
    first_step = next(x for x in rows(engine, t.logical_step_account) if x.request_id == first[1])
    assert first_step.round_no == 2


def test_second_request_never_returns_to_exhausted_account(engine, db, model_case):
    profile(engine, "claude")
    first, second = model_case(), model_case()
    with engine.begin() as conn:
        a = account(conn, position=1)
        b = account(conn, position=2)
    one, two = Adapter(engine), Adapter(engine)
    run(engine, first, one)
    mark = next(x for x in rows(engine, t.runtime_account) if x.id == a)
    run(engine, second, two)
    assert run(engine, second, two) == "quota"
    assert run(engine, first, one) == "quota"
    assert [x.route.account_id for x in one.seen] == [a]
    assert [x.route.account_id for x in two.seen] == [b]
    after = next(x for x in rows(engine, t.runtime_account) if x.id == a)
    assert (after.quota_exhausted_at, after.next_try_at) == (mark.quota_exhausted_at, mark.next_try_at)


def waiting(engine, seed, *, at=None):
    from tests.orchestration.test_claim_route import NOW

    at = at or NOW
    p, r, run_id = seed
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="planning"))
        result = claim(conn, p, run_id, "waiting", policy=policy(), now=at)
        from aegisflow.orchestration.claim import NotClaimed

        assert isinstance(result, NotClaimed) and result.reason == "quota"
    return seed


def test_wake_scheduled_job_atomic_idempotent_restart(engine, db, llm_seed):
    from aegisflow.orchestration.quota_wait import try_now, wake
    from aegisflow.orchestration.relay import defer_run
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    seed = llm_seed()
    p, r, run_id = seed
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    waiting(engine, seed)
    with engine.begin() as conn:
        assert defer_run(conn, p, run_id, 1, not_before=NOW + timedelta(hours=1))
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT scheduled_at FROM procrastinate_jobs WHERE status='todo'"))
    for _ in range(2):
        with engine.begin() as conn:
            assert try_now(conn, p, r, now=NOW) == "woken"
    with engine.begin() as conn:
        assert wake(conn, p, r, run_id, now=NOW)
        jobs = conn.execute(text("SELECT scheduled_at FROM procrastinate_jobs WHERE status='todo'")).all()
        assert len(jobs) == 1 and jobs[0].scheduled_at is None
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == run_id)) is None
        first = claim(conn, p, run_id, "restart", policy=policy(), now=NOW)
        assert isinstance(first, Lease)
    with engine.begin() as conn:
        assert not isinstance(claim(conn, p, run_id, "again", policy=policy(), now=NOW), Lease)
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == r)) == "planning"


@pytest.mark.parametrize("status", ["paused", "cancelled"])
def test_wake_checks_request_inside_lock(engine, db, llm_seed, status):
    from aegisflow.orchestration.quota_wait import try_now, wake, wake_ready
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    seed = llm_seed()
    p, r, run_id = seed
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    waiting(engine, seed)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == r).values(status=status))
        assert not wake(conn, p, r, run_id, now=NOW)
        assert try_now(conn, p, r, now=NOW) == "not_live"
        account(conn, position=2)
    assert wake_ready(engine, REGISTRY, policy()) == 0
    with engine.begin() as conn:
        assert not isinstance(claim(conn, p, run_id, "restart", policy=policy(), now=NOW), Lease)
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs WHERE status='todo'")) == 0


def test_new_checked_account_wakes_before_due_and_preview_is_read_only(engine, db, llm_seed):
    from aegisflow.orchestration.claim_route import preview
    from aegisflow.orchestration.quota_wait import wake_ready
    from aegisflow.orchestration.selector import Chosen
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    seed = llm_seed()
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=datetime.now(UTC) + timedelta(days=2))
    waiting(engine, seed)
    with engine.begin() as conn:
        b = account(conn, position=2)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        request = conn.execute(select(t.request).where(t.request.c.id == seed[1])).one()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == seed[2])).one()
        result = preview(conn, REGISTRY, policy(), request, stage, NOW)
        assert isinstance(result, Chosen) and result.account_id == b
    assert wake_ready(engine, REGISTRY, policy()) == 1
    assert wake_ready(engine, REGISTRY, policy()) == 0
    with engine.begin() as conn:
        assert isinstance(claim(conn, seed[0], seed[2], "restart", policy=policy(), now=NOW), Lease)


def test_probe_fifo_race_future_wait_and_stuck_expiry(engine, db, llm_seed):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    seeds = [llm_seed() for _ in range(3)]
    with engine.begin() as conn:
        a = account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    for i, seed in enumerate(seeds):
        waiting(engine, seed, at=NOW + timedelta(seconds=i))
    due = NOW + timedelta(hours=1)
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).values(not_before=due))
    barrier = Barrier(2, timeout=10)

    def race(seed):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return claim(conn, seed[0], seed[2], "race", policy=policy(), now=due)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(race, (seeds[1], seeds[0])))
    assert isinstance(results[0], NotClaimed)
    assert isinstance(results[1], Lease)
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_account.c.probe_attempt_id)) == results[1].attempt_id
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == seeds[1][2])) > due
    with engine.begin() as conn:
        result = claim(conn, seeds[2][0], seeds[2][2], "third", policy=policy(), now=due)
        assert isinstance(result, NotClaimed)
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == seeds[2][2])) > due
        # Từ chối probe lần nữa; qua 20 tick không có lượt mới.
        conn.execute(update(t.attempt).values(holds_write=False, ended_at=due))
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(
                probe_attempt_id=None,
                probe_project_id=None,
                probe_lease_expires_at=None,
                next_try_at=due + timedelta(hours=1),
            )
        )
    claims = 0
    for tick in range(20):
        with engine.begin() as conn:
            for seed in seeds[1:]:
                claims += isinstance(
                    claim(
                        conn, seed[0], seed[2], "tick", policy=policy(), now=due + timedelta(seconds=tick * 5)
                    ),
                    Lease,
                )
    assert claims == 0
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).values(next_try_at=due))
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id.in_([s[2] for s in seeds[1:]])).values(not_before=due)
        )
        result = claim(
            conn, seeds[2][0], seeds[2][2], "unstuck", policy=policy(), now=due + timedelta(minutes=3)
        )
        assert isinstance(result, Lease)


def test_new_key_epoch_retries_same_round_without_erasing_tried(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        a = account(conn)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    before = rows(engine, t.logical_step_account)[0].round_no
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(
                epoch=t.runtime_account.c.epoch + 1,
                quota_exhausted_at=None,
                quota_reset_at=None,
                next_try_at=None,
                rate_limited_until=None,
            )
        )
    run(engine, case, adapter)
    epochs = tuple(item.route.account_epoch for item in adapter.seen)
    assert len(epochs) == 2
    assert epochs[1] == epochs[0] + 1
    assert rows(engine, t.logical_step_account)[0].round_no == before
    assert rows(engine, t.logical_step_account_tried)[0].account_id == a
    assert run(engine, case, adapter) == "quota"
    seen_count = len(adapter.seen)
    assert seen_count == 2


def test_yield_wakes_oldest_then_answer_releases_followers(engine, db, model_case):
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.quota_wait import wake_ready

    profile(engine, "claude")
    cases = [model_case() for _ in range(3)]
    at = datetime.now(UTC)
    with engine.begin() as conn:
        a = account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    for case in cases:
        assert run(engine, case, Adapter(engine)) == "quota"
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == a).values(next_try_at=at))
        for case in cases:
            assert (
                conn.execute(
                    text(
                        "UPDATE procrastinate_jobs SET scheduled_at=:due "
                        "WHERE queueing_lock=:key AND status='todo'"
                    ),
                    {"due": at + timedelta(hours=1), "key": f"run:{case[2].id}:1"},
                ).rowcount
                == 1
            )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == cases[2][2].id).values(not_before=None))
    assert run(engine, cases[2], Adapter(engine)) == "quota"
    assert wake_ready(engine, REGISTRY, policy()) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == cases[0][2].id)) is None
        assert (
            conn.scalar(
                text("SELECT scheduled_at FROM procrastinate_jobs WHERE queueing_lock=:key"),
                {"key": f"run:{cases[0][2].id}:1"},
            )
            is None
        )

    class Answer(Adapter):
        def run(self, stage_input, output_dir, stop):
            receipt = super().run(stage_input, output_dir, stop)
            result = FakeAdapter(REGISTRY).run(stage_input, output_dir, stop)
            return result.model_copy(update={"receipts": receipt.receipts})

    answer = Answer(engine)
    run(engine, cases[0], answer)
    assert rows(engine, t.runtime_account)[0].quota_exhausted_at is None
    assert wake_ready(engine, REGISTRY, policy()) == 2
    for case in cases[1:]:
        run(engine, case, answer)
    actual_order = tuple(item.request_id for item in answer.seen)
    expected_order = tuple(case[1] for case in cases)
    assert actual_order == expected_order
    assert len([a for a in rows(engine, t.attempt) if a.stage_run_id in {c[2].id for c in cases}]) == 3


def test_restart_after_due_redelivers_once(engine, db, model_case):
    from aegisflow.orchestration.relay import redeliver

    profile(engine, "claude")
    case = model_case()
    at = datetime.now(UTC)
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    assert run(engine, case, Adapter(engine)) == "quota"
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).values(next_try_at=at - timedelta(seconds=1)))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case[2].id).values(not_before=at))
        conn.execute(
            text("UPDATE procrastinate_jobs SET status='succeeded' WHERE queueing_lock=:key"),
            {"key": f"run:{case[2].id}:1"},
        )
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 0
    with engine.connect() as conn:
        jobs = conn.execute(text("SELECT args FROM procrastinate_jobs WHERE status='todo'")).all()
        assert len(jobs) == 1
    adapter = Adapter(engine)
    run(engine, case, adapter)
    assert run(engine, case, adapter) == "quota"
    seen_count = len(adapter.seen)
    assert seen_count == 1
    assert len([a for a in rows(engine, t.attempt) if a.stage_run_id == case[2].id]) == 1


@pytest.mark.parametrize("action", ["paused", "cancelled"])
def test_try_now_races_stop_no_attempt(engine, db, llm_seed, action):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.api.controls import _cancel_remaining
    from aegisflow.orchestration.quota_wait import try_now
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    seed = llm_seed()
    p, r, run_id = seed
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    waiting(engine, seed)
    barrier = Barrier(2, timeout=10)

    def race(stop):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            if not stop:
                return try_now(conn, p, r, now=NOW)
            request = conn.execute(select(t.request).where(t.request.c.id == r).with_for_update()).one()
            if action == "cancelled":
                _cancel_remaining(conn, request, NOW)
            conn.execute(update(t.request).where(t.request.c.id == r).values(status=action))
            return action

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(race, (True, False)))
    assert results[1] in ("woken", "not_live")
    with engine.begin() as conn:
        assert not isinstance(claim(conn, p, run_id, "restart", policy=policy(), now=NOW), Lease)
        assert try_now(conn, p, r, now=NOW) == "not_live"
        assert not conn.execute(select(t.attempt).where(t.attempt.c.request_id == r)).all()


def test_try_now_keeps_live_probe_and_counters(engine, db, llm_seed):
    from aegisflow.orchestration.quota_wait import try_now
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    first, second = llm_seed(), llm_seed()
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=NOW, next_try_at=NOW)
        lease = claim(conn, first[0], first[2], "probe", policy=policy(), now=NOW)
        assert isinstance(lease, Lease)
        assert not isinstance(claim(conn, second[0], second[2], "wait", policy=policy(), now=NOW), Lease)
    before = rows(engine, t.runtime_account)[0]
    with engine.begin() as conn:
        assert try_now(conn, second[0], second[1], now=NOW) == "probe_running"
    after = rows(engine, t.runtime_account)[0]
    assert (after.next_try_at, after.probe_attempt_id, after.quota_exhausted_at) == (
        before.next_try_at,
        before.probe_attempt_id,
        before.quota_exhausted_at,
    )
    assert all(row.extra_attempts == 0 for row in rows(engine, t.request))


@pytest.mark.parametrize("change", ["enabled", "new_key", "available"])
def test_scan_wakes_changed_account_before_due(engine, db, llm_seed, change):
    from aegisflow.orchestration.quota_wait import wake_ready

    profile(engine, "claude")
    seed = llm_seed()
    at = datetime.now(UTC)
    with engine.begin() as conn:
        a = account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
        b = account(conn, enabled=False, position=2)
    waiting(engine, seed, at=at)
    with engine.begin() as conn:
        if change == "enabled":
            conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == b).values(enabled=True))
        else:
            values: dict[str, object] = dict(quota_exhausted_at=None, next_try_at=None)
            if change == "new_key":
                values["epoch"] = t.runtime_account.c.epoch + 1
            conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == a).values(**values))
    assert wake_ready(engine, REGISTRY, policy()) == 1
    with engine.begin() as conn:
        assert isinstance(claim(conn, seed[0], seed[2], "restart", policy=policy()), Lease)


def test_scan_failure_does_not_stop_other_waiter(engine, db, llm_seed, monkeypatch, caplog):
    from aegisflow.orchestration import claim_route
    from aegisflow.orchestration.quota_wait import wake_ready

    profile(engine, "claude")
    seeds = [llm_seed(), llm_seed()]
    at = datetime.now(UTC)
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    for seed in seeds:
        waiting(engine, seed, at=at)
    with engine.begin() as conn:
        account(conn, position=2)
    original = claim_route.preview

    def broken(conn, registry, policy, request, run, now):
        if request.id == seeds[0][1]:
            raise ValueError("private detail")
        return original(conn, registry, policy, request, run, now)

    monkeypatch.setattr(claim_route, "preview", broken)
    assert wake_ready(engine, REGISTRY, policy()) == 1
    assert "quota_wake ValueError" in caplog.text and "private detail" not in caplog.text
    monkeypatch.setattr(claim_route, "preview", original)
    assert wake_ready(engine, REGISTRY, policy()) == 1


def test_busy_account_released_wakes_early(engine, db, llm_seed):
    from aegisflow.orchestration.quota_wait import wake_ready

    profile(engine, "claude")
    first, second = llm_seed(), llm_seed()
    at = datetime.now(UTC)
    with engine.begin() as conn:
        account(conn, max_parallel=1)
        lease = claim(conn, first[0], first[2], "holder", policy=policy(), now=at)
        assert isinstance(lease, Lease)
        assert not isinstance(claim(conn, second[0], second[2], "waiter", policy=policy(), now=at), Lease)
    with engine.connect() as conn:
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == second[2])).one()
        assert stage.reason == "busy" and stage.not_before > at
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == lease.attempt_id)
            .values(
                ended_at=at,
                holds_write=False,
            )
        )
    assert wake_ready(engine, REGISTRY, policy()) == 1
    with engine.begin() as conn:
        assert isinstance(claim(conn, second[0], second[2], "restart", policy=policy()), Lease)


def test_try_now_preserves_tried_mark_and_retry_counts(engine, db, model_case):
    from aegisflow.orchestration.quota_wait import try_now

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    assert run(engine, case, adapter) == "quota"
    step = rows(engine, t.logical_step_account)[0]
    tried = rows(engine, t.logical_step_account_tried)
    extra = rows(engine, t.request)[0].extra_attempts
    mark = rows(engine, t.runtime_account)[0].quota_exhausted_at
    at = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(text("UPDATE procrastinate_jobs SET status='succeeded' WHERE status='todo'"))
    for _ in range(2):
        with engine.begin() as conn:
            assert try_now(conn, case[0], case[1], now=at) == "woken"
    after = rows(engine, t.logical_step_account)[0]
    assert (after.round_no, after.quota_retries) == (step.round_no, step.quota_retries)
    assert rows(engine, t.logical_step_account_tried) == tried
    assert rows(engine, t.request)[0].extra_attempts == extra
    account_row = rows(engine, t.runtime_account)[0]
    assert account_row.quota_exhausted_at == mark and account_row.next_try_at == at
    with engine.connect() as conn:
        jobs = conn.execute(
            text("SELECT queueing_lock, scheduled_at FROM procrastinate_jobs WHERE status='todo'")
        ).all()
        assert len(jobs) == 1 and jobs[0].scheduled_at is None
        assert jobs[0].queueing_lock == f"run:{case[2].id}:2"


def test_busy_wait_does_not_pin_a_step_that_never_ran(engine, db, llm_seed):
    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import NOW

    profile(engine, "claude")
    profile(engine, "codex")
    first, second = llm_seed(), llm_seed()
    with engine.begin() as conn:
        a = account(conn, max_parallel=1)
        assert isinstance(claim(conn, first[0], first[2], "holder", policy=policy(), now=NOW), Lease)
        waited = claim(conn, second[0], second[2], "waiter", policy=policy(), now=NOW)
        assert isinstance(waited, NotClaimed) and waited.reason == "busy"
        # Claude hết quota trước khi bước này chạy lần nào: vẫn được sang Codex.
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == a)
            .values(quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
        )
        conn.execute(update(t.attempt).values(holds_write=False, ended_at=NOW))
        codex = account(conn, "codex")
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == second[2]).values(not_before=None))
        lease = claim(conn, second[0], second[2], "next", policy=policy(), now=NOW)
        assert isinstance(lease, Lease)
        assert conn.scalar(select(t.attempt.c.account_id).where(t.attempt.c.id == lease.attempt_id)) == codex


def test_available_model_wakes_assigned_api_account(engine, db, llm_seed, tmp_path):
    from uuid import uuid4

    from aegisflow.orchestration.quota_wait import wake_ready
    from aegisflow.runtime import accounts
    from aegisflow.runtime.sealed_box import WorkerBox

    WorkerBox(engine, tmp_path)
    owner = uuid4().hex

    profile(engine, "claude")
    seed = llm_seed()
    at = datetime.now(UTC)
    with engine.begin() as conn:
        first = account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
        candidate = account(conn, position=2)
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item="planner",
                level="",
                revision=1,
                changed_by="owner",
                choices=[{"account_id": identity, "model": "strong"} for identity in (first, candidate)],
            )
        )
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == candidate)
            .values(kind="api_key", credential_version="1", auth_style="x_api_key")
        )
        conn.execute(
            update(t.runtime_account_model)
            .where(
                t.runtime_account_model.c.account_id == candidate, t.runtime_account_model.c.model == "strong"
            )
            .values(status="not_allowed", allowed=False)
        )
    waiting(engine, seed, at=at)
    assert wake_ready(engine, REGISTRY, policy()) == 0
    with engine.begin() as conn:
        draft = accounts.create_draft(
            conn,
            owner,
            accounts.AccountForm(provider="anthropic", kind="api_key", label="Fake"),
            None,
            account_id=candidate,
            purpose="models",
        )
        # Chủ sở hữu bật model này: việc kiểm chỉ hỏi đúng một model rồi mới bật.
        conn.execute(
            update(accounts.DRAFT)
            .where(accounts.DRAFT.c.id == draft["id"])
            .values(result={"lines": [], "models": [{"model": "strong", "status": "not_checked"}]})
        )
        check_claim = accounts.claim_draft(conn, draft["id"], "worker")
        assert check_claim is not None
    with engine.begin() as conn:
        assert accounts.finish_check(
            conn,
            check_claim,
            "worker",
            "ok",
            {"lines": ["ok"], "models": [{"model": "strong", "status": "available"}]},
        )
    assert wake_ready(engine, REGISTRY, policy()) == 1
    with engine.begin() as conn:
        lease = claim(conn, seed[0], seed[2], "restart", policy=policy())
        assert isinstance(lease, Lease)
        assert (
            conn.scalar(select(t.attempt.c.account_id).where(t.attempt.c.id == lease.attempt_id)) == candidate
        )


@pytest.mark.parametrize("checked", [False, True])
def test_account_refused_for_its_model_is_used_again_once_the_model_passes(engine, db, model_case, checked):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        refused = account(conn, position=1)
        account(conn, position=2)
    run(engine, case, Adapter(engine, "model_not_allowed"))
    run(engine, case, Adapter(engine))
    idle = Adapter(engine)
    run(engine, case, idle)  # hết tài khoản dùng được: bước vào trạng thái chờ
    assert idle.seen == []
    assert rows(engine, t.logical_step_account)[0].waiting_since is not None
    if checked:
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account_model)
                .where(t.runtime_account_model.c.account_id == refused)
                .values(status="available", source="check", checked_at=datetime.now(UTC))
            )
    assert wake_ready(engine, REGISTRY, policy()) == (1 if checked else 0)
    adapter = Adapter(engine)
    run(engine, case, adapter)
    assert [x.route.account_id for x in adapter.seen] == ([refused] if checked else [])


def test_first_call_refusals_release_funds(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        for position in range(1, 4):
            account(conn, position=position)

    class FirstRefusal(Adapter):
        def run(self, stage_input, output_dir, stop):
            return (
                super()
                .run(stage_input, output_dir, stop)
                .model_copy(update={"receipts": (), "usage_complete": True})
            )

    adapter = FirstRefusal(engine)
    run(engine, case, adapter)
    stage_budget = REGISTRY.stages[case[2].stage_id].budget
    assert stage_budget is not None and stage_budget.max_tokens is not None
    with engine.begin() as conn:
        conn.execute(
            update(t.budget_fund)
            .where(t.budget_fund.c.scope == "request")
            .values(limit_tokens=2 * stage_budget.max_tokens)
        )
    for _ in range(2):
        run(engine, case, adapter)
    assert run(engine, case, adapter) == "quota"
    assert len(adapter.seen) == 3
    for fund in rows(engine, t.budget_fund):
        assert fund.held_tokens == 0 and fund.spent_tokens == 0


def test_partial_refusal_keeps_remaining_fund(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn)

    class Partial(Adapter):
        def run(self, stage_input, output_dir, stop):
            return super().run(stage_input, output_dir, stop).model_copy(update={"usage_complete": False})

    adapter = Partial(engine)
    run(engine, case, adapter)
    fund = next(f for f in rows(engine, t.budget_fund) if f.scope == "request")
    assert fund.held_tokens > 0 and fund.spent_tokens == 12
    assert rows(engine, t.reservation)[0].status == "pending"


def test_ten_refused_probes_leave_funds_untouched(engine, db, model_case):
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        identity = account(conn)

    class FirstRefusal(Adapter):
        def run(self, stage_input, output_dir, stop):
            return (
                super()
                .run(stage_input, output_dir, stop)
                .model_copy(update={"receipts": (), "usage_complete": True})
            )

    adapter = FirstRefusal(engine)
    workflow = REGISTRY.workflows["small-change"].model_copy(update={"max_extra_attempts_per_request": 12})
    registry = REGISTRY.model_copy(
        update={"workflows": dict(REGISTRY.workflows) | {"small-change": workflow}}
    )
    for _ in range(10):
        execute.run_stage(engine, case[3], adapter, registry, policy(), case[0], case[2].id, "worker")
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == identity)
                .values(next_try_at=datetime.now(UTC) - timedelta(minutes=1))
            )
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case[2].id).values(not_before=None))
    assert len(adapter.seen) == 10
    for fund in rows(engine, t.budget_fund):
        assert fund.held_tokens == 0 and fund.spent_tokens == 0


@pytest.mark.parametrize("kind", ["quota", "rate_limit"])
def test_parallel_refusal_leaves_peer_running_and_blocks_new_stages(engine, db, model_case, kind):
    import threading

    from aegisflow.execution.fake_adapter import FakeAdapter

    profile(engine, "claude")
    peer, failing, pending = (model_case() for _ in range(3))
    with engine.begin() as conn:
        identity = account(conn, max_parallel=2)
    entered, release = threading.Event(), threading.Event()
    outcomes = []

    class Peer(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            assert stage_input.route is not None and stage_input.route.account_id == identity
            entered.set()
            assert release.wait(10)
            assert not stop()
            return super().run(stage_input, output_dir, stop)

    thread = threading.Thread(target=lambda: outcomes.append(run(engine, peer, Peer(REGISTRY))))
    thread.start()
    try:
        assert entered.wait(5)
        refused = Adapter(engine, kind)
        run(engine, failing, refused)
        assert len(refused.seen) == 1 and refused.seen[0].route.account_id == identity
        next_adapter = Adapter(engine, kind)
        run(engine, pending, next_adapter)
        assert next_adapter.seen == []
        assert thread.is_alive()
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert outcomes == ["accepted"]
