"""Kết quả từ chối bền trước tất toán và phục hồi đúng generation."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.exc import OperationalError

from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.orchestration import execute, recovery
from aegisflow.orchestration import quota_outcome as q
from aegisflow.orchestration.claim import NotClaimed, claim
from aegisflow.orchestration.commit import fail_attempt
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.runtime.observe import runtime_probe
from aegisflow.runtime.refusal import Refusal
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_claim_route import account, policy, profile
from tests.usage.test_worker_budget import model_case  # noqa: F401

POLICY = EnginePolicy()
QUOTA = Refusal(kind="quota", source="claude_rate_limit")


def runtime(engine, lease, *, closed=True):
    key = uuid4().hex
    route = getattr(lease, "route", None)
    with engine.begin() as conn:
        if route is None:
            conn.execute(
                insert(t.runtime_profile).values(
                    id=key,
                    cli="claude",
                    cli_version="2.1.332",
                    os="linux",
                    backend="test",
                    binary_sha256="a" * 64,
                )
            )
            conn.execute(
                insert(t.runtime_account).values(id=key, provider="anthropic", label="test", status="active")
            )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=lease.project_id,
                attempt_id=lease.attempt_id,
                profile_id=route.cli + "-linux" if route else key,
                account_id=route.account_id if route else key,
                account_epoch=route.account_epoch if route else 7,
                container_name=key,
                extinction="confirmed" if closed else "unknown",
                closed_at=datetime.now(UTC) if closed else None,
            )
        )
    return key


def expired(lease):
    return recovery.ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )


def recover(engine, lease, probe=None, policy=POLICY):
    return recovery.recover(
        engine,
        expired(lease),
        probe or runtime_probe(engine, None),
        registry=REGISTRY,
        policy=policy,
        now=lease.expires_at,
    )


def rows(engine, table, project):
    with engine.connect() as conn:
        return conn.execute(select(table).where(table.c.project_id == project)).all()


@pytest.mark.parametrize(
    "offset,expected",
    [
        (-1, False),
        (0, False),
        (1, True),
        (8 * 86400, True),
        (8 * 86400 + 1, False),
        (None, False),
        ("bad", False),
    ],
)
def test_reset_window_first_record_is_immutable(engine, commit_case, offset, expected):
    case = commit_case()
    runtime(engine, case.lease)
    at = datetime.now(UTC)
    value = at + timedelta(seconds=offset) if isinstance(offset, int) else offset
    refusal = QUOTA.model_copy(update={"resets_at": value})
    q.record_refusal(engine, case.lease, refusal, now=at)
    q.record_refusal(engine, case.lease, Refusal(kind="auth", source="claude_auth"), now=at)
    (row,) = rows(engine, t.attempt_quota_outcome, case.p)
    assert row.kind == "quota"
    assert row.reset_at == (value if expected else None)


def test_simulated_attempt_has_no_outcome(engine, commit_case):
    case = commit_case()
    q.record_refusal(engine, case.lease, QUOTA)
    assert rows(engine, t.attempt_quota_outcome, case.p) == []


class WorkerDeath(BaseException):
    pass


@pytest.mark.parametrize("point", ["recorded", "settled", "committed", "database"])
def test_worker_death_replayed_three_times(db, engine, model_case, tmp_path, monkeypatch, point):  # noqa: F811
    profile(engine, "claude")
    with engine.begin() as conn:
        conn.execute(update(t.runtime_profile).values(cli_version="2.1.332"))
    project, request, stage, store = model_case()
    run = stage.id
    with engine.begin() as conn:
        account(conn, position=1)
        account(conn, position=2)
    seen = []
    original_settle, original_fail, original_begin = execute._settle, execute.fail_attempt, engine.begin
    original_record = q.record_refusal
    committed = False

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            data = stage_input
            seen.append(data)
            key = runtime(engine, data)
            spool(tmp_path, key, data, quota_stdout())
            return StageResult(
                error_kind=ErrorKind.QUOTA,
                refusal=QUOTA,
                receipts=(
                    UsageRecord(
                        provider="anthropic",
                        adapter_namespace="test",
                        adapter_call_key=data.attempt_id,
                        input_total=10,
                        output_total=2,
                    ),
                ),
                usage_complete=True,
            )

    def settle(*args):
        if point != "database":
            assert len(rows(engine, t.attempt_quota_outcome, project)) == 1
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

    def broken_record(*args, **kwargs):
        raise OperationalError("record_refusal", None, Exception("test_database_error"))

    monkeypatch.setattr(execute, "_settle", settle)
    monkeypatch.setattr(execute, "fail_attempt", fail)
    monkeypatch.setattr(engine, "begin", begin)
    if point == "database":
        monkeypatch.setattr(execute, "record_refusal", broken_record)
    if point == "database":
        assert (
            execute.run_stage(
                engine,
                store,
                Adapter(),
                REGISTRY,
                policy(),
                project,
                run,
                "worker",
            )
            == "recovery_required"
        )
    else:
        with pytest.raises(WorkerDeath):
            execute.run_stage(
                engine,
                store,
                Adapter(),
                REGISTRY,
                policy(),
                project,
                run,
                "worker",
            )
    monkeypatch.setattr(engine, "begin", original_begin)
    monkeypatch.setattr(q, "record_refusal", original_record)
    data = seen[0]
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == data.attempt_id)).one()
    from aegisflow.orchestration.claim import Lease

    lease = Lease(
        project_id=project,
        request_id=request,
        run_id=run,
        attempt_id=data.attempt_id,
        generation=data.generation,
        policy_epoch=data.policy_epoch,
        expires_at=attempt.lease_expires_at,
    )
    probe = runtime_probe(engine, None, data_dir=tmp_path, registry=REGISTRY)
    for _ in range(3):
        recover(engine, lease, probe, policy())
    assert len(rows(engine, t.attempt_quota_outcome, project)) == 1
    assert all(row.cause != "temporary" for row in rows(engine, t.retry_grant, project))
    assert rows(engine, t.request, project)[0].extra_attempts == 1
    assert len([row for row in rows(engine, t.manager_decision, project) if row.cause == "quota"]) == 1
    assert len(rows(engine, t.retry_grant, project)) == 1
    assert (
        len(
            [
                row
                for row in rows(engine, t.outbox, project)
                if row.topic == "stage.ready"
                and row.payload.get("run_id") == run
                and row.payload.get("generation") == data.generation + 1
            ]
        )
        == 1
    )
    assert sum(row.step == "decided" for row in rows(engine, t.recovery_step, project)) == (
        point != "committed"
    )
    if point in ("settled", "committed"):
        assert len(rows(engine, t.usage_record, project)) == 1
        assert rows(engine, t.reservation, project)[0].status == "settled"
        assert rows(engine, t.reservation, project)[0].spent_tokens == 12
    else:
        reservation = rows(engine, t.reservation, project)[0]
        assert reservation.status == "pending"
        assert reservation.reserved_tokens > reservation.spent_tokens


def quota_stdout():
    return (
        b'{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","isUsingOverage":false}}\n'
        b'{"type":"result","is_error":true,"api_error_status":429}\n'
    )


def spool(root, key, lease, stdout):
    path = root / "runtime" / key / "state/run.spool"
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = SpoolWriter(
        path,
        SpoolHeader(
            lease.attempt_id,
            lease.generation,
            getattr(getattr(lease, "route", None), "account_epoch", 7),
            "worker",
        ),
        max_bytes=4 * 1024 * 1024,
    )
    writer.append("stdout", stdout)
    return path


@pytest.mark.parametrize(
    "mode,kind",
    [
        ("quota", "quota"),
        ("corrupt", None),
        ("missing", None),
        ("torn", "quota"),
        ("torn_without_refusal", None),
        ("wrong_generation", None),
        ("wrong_epoch", None),
        ("repository", None),
    ],
)
def test_recovery_classifies_only_trusted_spool(engine, commit_case, tmp_path, mode, kind):
    case = commit_case()
    key = runtime(engine, case.lease)
    data = (
        b'{"type":"user","message":{"content":"HTTP 429 quota"}}\n'
        if mode in ("repository", "torn_without_refusal")
        else quota_stdout()
    )
    path = spool(tmp_path, key, case.lease, data)
    if mode == "corrupt":
        path.write_bytes(b"broken")
    elif mode == "missing":
        path.unlink()
    elif mode == "torn":
        with path.open("ab") as file:
            file.write(b"AF1")
    elif mode in ("wrong_generation", "wrong_epoch"):
        path.unlink()
        if mode == "wrong_generation":
            spool(tmp_path, key, case.lease.model_copy(update={"generation": 99}), data)
        else:
            spool(tmp_path, key, case.lease, data).write_bytes(
                path.read_bytes().replace(b'"policy_epoch":7', b'"policy_epoch":8')
            )
    probe = runtime_probe(engine, None, data_dir=tmp_path, registry=REGISTRY)
    for _ in range(3):
        recover(engine, case.lease, probe)
    outcomes = rows(engine, t.attempt_quota_outcome, case.p)
    assert [row.kind for row in outcomes] == ([kind] if kind else [])
    if kind:
        assert all(row.cause != "temporary" for row in rows(engine, t.retry_grant, case.p))
        attempt = next(row for row in rows(engine, t.attempt, case.p) if row.id == case.lease.attempt_id)
        assert attempt.error_kind == "quota"
    else:
        assert len([row for row in rows(engine, t.retry_grant, case.p) if row.cause == "temporary"]) == 1


@pytest.mark.parametrize("normal", [True, False])
def test_unconfirmed_end_blocks_new_claim(engine, commit_case, normal):
    case = commit_case()
    runtime(engine, case.lease, closed=False)
    q.record_refusal(engine, case.lease, QUOTA)
    if normal:
        with engine.begin() as conn:
            fail_attempt(conn, case.lease, ErrorKind.QUOTA, registry=REGISTRY, policy=POLICY, now=case.at)
    else:
        # Ngay cả probe báo stopped cũng phải đối chiếu bản ghi runtime.
        recover(engine, case.lease, lambda _: recovery.Observations(process="stopped", external="clear"))
    assert rows(engine, t.request, case.p)[0].blocked_reason == "reconciliation_required"
    assert rows(engine, t.retry_grant, case.p) == []
    with engine.begin() as conn:
        assert isinstance(claim(conn, case.p, case.run, "again", policy=POLICY), NotClaimed)


def test_cancel_before_recovery_decision_wins(engine, commit_case):
    case = commit_case()
    runtime(engine, case.lease)
    q.record_refusal(engine, case.lease, QUOTA)

    def cancel(_):
        with engine.begin() as conn:
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(status="cancelled"))
        return recovery.Observations(process="stopped", external="clear")

    assert recover(engine, case.lease, cancel).reason == "request_terminal"
    assert rows(engine, t.request, case.p)[0].status == "cancelled"
    assert rows(engine, t.retry_grant, case.p) == []


def test_claim_checks_unconfirmed_legacy_attempt(engine, commit_case):
    case = commit_case()
    runtime(engine, case.lease, closed=False)
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(ended_at=case.at, holds_write=False)
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="queued"))
    with engine.begin() as conn:
        result = claim(conn, case.p, case.run, "again", policy=POLICY, now=case.lease.expires_at)
        assert isinstance(result, NotClaimed)
        assert result.reason == "reconciliation_required"
    assert rows(engine, t.request, case.p)[0].blocked_reason == "reconciliation_required"
    assert len([row for row in rows(engine, t.attempt, case.p) if row.stage_run_id == case.run]) == 1


@pytest.mark.parametrize("kind", ["quota", "rate_limit"])
def test_provider_refusal_sets_attempt_outcome(engine, commit_case, kind):
    case = commit_case()
    runtime(engine, case.lease)
    q.record_outcome(engine, case.lease, kind, "claude_rate_limit")
    with engine.begin() as conn:
        fail_attempt(
            conn,
            case.lease,
            ErrorKind.QUOTA,
            registry=REGISTRY,
            policy=POLICY,
            now=case.lease.expires_at - timedelta(seconds=1),
        )
    attempt = next(row for row in rows(engine, t.attempt, case.p) if row.id == case.lease.attempt_id)
    assert attempt.ended_at is not None
    assert attempt.outcome == "quota"


@pytest.mark.parametrize(
    ("kind", "error_kind", "outcome"),
    [
        ("quota", ErrorKind.QUOTA, "quota"),
        ("rate_limit", ErrorKind.QUOTA, "quota"),
        ("auth", ErrorKind.AUTH, "failed"),
    ],
)
def test_run_stage_refusal_sets_attempt_outcome(  # noqa: F811
    engine,
    model_case,  # noqa: F811
    kind,
    error_kind,
    outcome,  # noqa: F811
):
    from types import SimpleNamespace

    from aegisflow.orchestration.execute import run_stage

    project, _, stage, store = model_case()
    run = stage.id
    refusal = Refusal(kind=kind, source="claude_auth" if kind == "auth" else "claude_rate_limit")

    class RefusingAdapter:
        def run(self, stage_input, output_dir, stop):
            runtime(engine, SimpleNamespace(project_id=project, attempt_id=stage_input.attempt_id))
            return StageResult(error_kind=error_kind, refusal=refusal, model_called=True)

    result = run_stage(
        engine,
        store,
        RefusingAdapter(),
        REGISTRY,
        POLICY,
        project,
        run,
        "worker",
    )
    assert result == "failed"
    attempt = next(row for row in rows(engine, t.attempt, project) if row.stage_run_id == run)
    assert (attempt.outcome, attempt.error_kind) == (outcome, error_kind.value)
