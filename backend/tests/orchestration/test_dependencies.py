"""Phụ thuộc cùng project và bằng chứng quyết định trên PostgreSQL thật."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace

import pytest
from alembic import command
from sqlalchemy import func, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config, migrate
from aegisflow.delivery.merge_state import record_merged
from aegisflow.events import enqueue
from aegisflow.orchestration.attempts import authorize_extra_attempt
from aegisflow.orchestration.dependencies import DependencyError, set_dependencies, waiting_on
from aegisflow.orchestration.relay import redeliver, relay
from tests.orchestration.conftest import REGISTRY

AT = datetime(2026, 12, 25, tzinfo=UTC)


def row(conn, request):
    return conn.execute(select(t.request).where(t.request.c.id == request)).one()


@pytest.fixture
def case(engine, member_project, make_request, owner, bind_repository):
    p = member_project("dependencies")
    bind_repository(p, clone_path=None, remote_sha="a" * 40, check_source="simulated")
    ids = tuple(make_request(p) for _ in range(3))

    def put(request, needed):
        with engine.begin() as conn:
            set_dependencies(conn, p, request, needed, owner)

    return SimpleNamespace(p=p, ids=ids, put=put, owner=owner, engine=engine)


@pytest.mark.parametrize("length", (1, 2, 3))
def test_cycles(case, length):
    ids = case.ids[:length]
    for a, b in zip(ids, ids[1:], strict=False):
        case.put(a, (b,))
    with pytest.raises(DependencyError, match="dependency_self" if length == 1 else "dependency_cycle"):
        case.put(ids[-1], (ids[0],))


def test_opposite_dependencies_race(case):
    a, b, _ = case.ids
    barrier = Barrier(2, timeout=10)

    def put(pair):
        with case.engine.begin() as conn:
            barrier.wait()
            try:
                set_dependencies(conn, case.p, pair[0], (pair[1],), case.owner)
            except DependencyError as error:
                return error.code
        return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(put, ((a, b), (b, a)))) == ["dependency_cycle", "ok"]


def test_refusals_and_replace(case, make_project, make_request):
    a, b, c = case.ids
    foreign = make_request(make_project("other"))
    for needed in (foreign, "absent"):
        with pytest.raises(DependencyError, match="dependency_unknown"):
            case.put(a, (needed,))
    with pytest.raises(DependencyError, match="dependency_limit"):
        case.put(a, tuple(str(i) for i in range(21)))
    case.put(a, (b, c))
    case.put(a, (c,))
    with case.engine.begin() as conn:
        assert tuple(r.id for r in waiting_on(conn, row(conn, a))) == (c,)
        conn.execute(update(t.request).where(t.request.c.id == c).values(status="cancelled"))
    with pytest.raises(DependencyError, match="dependency_closed"):
        case.put(b, (c,))
    with case.engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=case.p,
                request_id=a,
                id="first",
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
    with pytest.raises(DependencyError, match="dependency_locked"):
        case.put(a, ())
    with case.engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == b).values(base_sha="a" * 40))
    with pytest.raises(DependencyError, match="dependency_locked"):
        case.put(b, ())


def submit(case, request):
    with case.engine.begin() as conn:
        enqueue(conn, case.p, "request.submitted", "submit:" + request, {"request_id": request})


def merge(conn, request):
    conn.execute(update(t.request).where(t.request.c.id == request).values(status="pr_open"))
    record_merged(
        conn,
        row(conn, request),
        sha="b" * 40,
        source="external",
        verification="external_unverified",
        at=AT,
        actor_id=None,
    )


def test_waiting_has_no_work_then_two_merges(case):
    a, b, c = case.ids
    case.put(a, (b, c))
    submit(case, a)
    for _ in range(3):
        relay(case.engine, REGISTRY)
        redeliver(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is None
        for table in (t.stage_run, t.attempt, t.event, t.reservation):
            assert conn.scalar(select(func.count()).select_from(table)) == 0
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs")) == 0
    with case.engine.begin() as conn:
        merge(conn, b)
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is None
        assert tuple(r.id for r in waiting_on(conn, row(conn, a))) == (c,)
    with case.engine.begin() as conn:
        merge(conn, c)
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha == "a" * 40
        assert conn.scalar(select(func.count()).select_from(t.stage_run)) == 1


def test_merge_wake_is_atomic_and_idempotent(case):
    a, b, _ = case.ids
    case.put(a, (b,))
    with case.engine.connect() as conn:
        tx = conn.begin()
        merge(conn, b)
        assert conn.scalar(select(func.count()).select_from(t.outbox)) == 1
        tx.rollback()
        assert conn.scalar(select(func.count()).select_from(t.outbox)) == 0
    with case.engine.begin() as conn:
        merge(conn, b)
        record_merged(
            conn,
            row(conn, b),
            sha="b" * 40,
            source="external",
            verification="external_unverified",
            at=AT,
            actor_id=None,
        )
        assert conn.scalar(select(func.count()).select_from(t.outbox)) == 1


def test_add_races_merge_is_reconciled(case):
    a, b, _ = case.ids
    submit(case, a)
    # Phát ban đầu đã xong trong khi chưa có dependency.
    with case.engine.begin() as conn:
        conn.execute(update(t.outbox).values(done_at=AT))
    barrier = Barrier(2, timeout=10)

    def run(action):
        with case.engine.begin() as conn:
            barrier.wait()
            if action == "add":
                set_dependencies(conn, case.p, a, (b,), case.owner)
            else:
                merge(conn, b)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, ("add", "merge")))
    redeliver(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is not None
        assert conn.scalar(select(func.count()).select_from(t.stage_run)) == 1


def test_cancelled_dependency_blocks_and_removal_resumes(case, client, signed_in, db):
    from tests.api.test_controls import control

    a, b, _ = case.ids
    case.put(a, (b,))
    assert control(client, signed_in, db, case.p, b, "cancel").status_code == 200
    with case.engine.connect() as conn:
        wake = conn.execute(select(t.outbox).where(t.outbox.c.topic == "request.advance")).one()
        assert wake.payload == {"request_id": a}
        assert wake.dedupe_key == f"dependency:{a}:{b}:cancelled"
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).blocked_reason == "dependency_cancelled"
        assert row(conn, a).base_sha is None
    refused = control(client, signed_in, db, case.p, a, "resume")
    assert refused.status_code == 422 and refused.json()["reasons"] == ["waiting_dependency"]
    case.put(a, ())
    assert control(client, signed_in, db, case.p, a, "resume").status_code == 200
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is not None
        assert row(conn, a).blocked_reason is None
        assert conn.scalar(select(func.count()).select_from(t.retry_grant)) == 0


@pytest.mark.parametrize("values", ({"draft": True}, {"status": "paused"}))
def test_draft_or_paused_dependent_not_started(case, values):
    a, b, _ = case.ids
    case.put(a, (b,))
    with case.engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == a).values(**values))
        merge(conn, b)
    relay(case.engine, REGISTRY)
    redeliver(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is None
        assert conn.scalar(select(func.count()).select_from(t.stage_run)) == 0


def test_manager_old_row_roundtrip_and_repeated_event(case):
    a = case.ids[0]
    with case.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO manager_decision "
                "(project_id,id,request_id,code,cause,action,remaining_retries) "
                "VALUES (:p,'old',:r,'extra_attempt','temporary','granted',1)"
            ),
            {"p": case.p, "r": a},
        )
        command.downgrade(alembic_config(conn), "0011_budget_policy")
        assert conn.scalar(text("SELECT count(*) FROM manager_decision WHERE id='old'")) == 1
        migrate(conn)
        assert conn.execute(select(t.manager_decision.c.rule)).scalar_one() is None
        first = authorize_extra_attempt(
            conn, row(conn, a), "job", "temporary", registry=REGISTRY, event_key="failure:1"
        )
        second = authorize_extra_attempt(
            conn, row(conn, a), "job", "temporary", registry=REGISTRY, event_key="failure:1"
        )
        assert first == second
        assert conn.scalar(select(func.count()).select_from(t.manager_decision)) == 2
        decision = conn.execute(
            select(t.manager_decision).where(t.manager_decision.c.event_key == "failure:1")
        ).one()
        assert decision.rule == "extra_attempt.temporary"
        assert decision.before == {"extra_attempts": 0}
        assert decision.after == {"extra_attempts": 1, "grant_ordinal": 1, "allowed": True}


def test_stale_base_waits_until_sync_with_ancestor_proof(
    case, tmp_path, settings, monkeypatch, active_transactions
):
    from aegisflow.delivery.git import _run, run_git
    from aegisflow.orchestration.base_cycle import BaseCycle
    from tests.orchestration.base_fixtures import commit

    clone = tmp_path / "clone"
    clone.mkdir()
    run_git(clone, "init", "--bare")
    tree = run_git(clone, "mktree", input=b"").decode().strip()
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"))
    }
    old = _run(clone, ("commit-tree", tree), b"initial", None, 10, 1024, env).decode().strip()
    merged = commit(clone, old, {"change.txt": "merged\n"})
    head = commit(clone, merged, {"later.txt": "later\n"})
    a, b, _ = case.ids
    case.put(a, (b,))
    with case.engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == case.p)
            .values(
                clone_path=str(clone),
                remote_sha=old,
                identity="https://github.com/example/repo",
                check_source="worker",
            )
        )
        conn.execute(update(t.request).where(t.request.c.id == b).values(status="pr_open"))
        record_merged(
            conn,
            row(conn, b),
            sha=merged,
            source="external",
            verification="external_unverified",
            at=AT,
            actor_id=None,
        )
    submit(case, a)
    relay(case.engine, REGISTRY)
    redeliver(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is None
        assert len(waiting_on(conn, row(conn, a))) == 1
    cycle = BaseCycle(case.engine, settings.model_copy(update={"github": "real"}))

    class Transport:
        tip = old

        def fetch(self, *args):
            assert all(
                c.get_execution_options().get("isolation_level") == "AUTOCOMMIT" for c in active_transactions
            )
            return self.tip

    transport = Transport()
    monkeypatch.setattr(cycle, "resources", lambda row, repo: (None, transport, clone))
    assert cycle()
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha is None
    transport.tip = head
    cycle.checked.clear()
    assert cycle()
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha == head
        assert waiting_on(conn, row(conn, a)) == ()
        assert conn.scalar(select(func.count()).select_from(t.stage_run)) == 1
        # Base đã chụp vẫn dùng bằng chứng của chính nó.
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == case.p)
            .values(remote_sha=old)
        )
        assert waiting_on(conn, row(conn, a)) == ()


def test_stage_event_replay_after_grant_used_and_refusal(case):
    from aegisflow.orchestration.attempts import Grant, Refused, use_grant

    a = case.ids[0]
    with case.engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=case.p,
                request_id=a,
                id="failed-run",
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="failed",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=case.p,
                request_id=a,
                stage_run_id="failed-run",
                id="attempt",
                generation=1,
                policy_epoch=0,
            )
        )
        first = authorize_extra_attempt(conn, row(conn, a), "failed-run", "temporary", registry=REGISTRY)
        assert isinstance(first, Grant)
        use_grant(conn, first, "failed-run")
        assert (
            authorize_extra_attempt(conn, row(conn, a), "failed-run", "temporary", registry=REGISTRY) == first
        )
        conn.execute(update(t.attempt).values(generation=2))
        refused = authorize_extra_attempt(conn, row(conn, a), "failed-run", "temporary", registry=REGISTRY)
        assert refused == Refused(reason="retry_limit")
        assert (
            authorize_extra_attempt(conn, row(conn, a), "failed-run", "temporary", registry=REGISTRY)
            == refused
        )
        decisions = conn.execute(select(t.manager_decision).order_by(t.manager_decision.c.at)).all()
        assert len(decisions) == 2
        assert all(d.stage_run_id == "failed-run" and d.event_key is not None for d in decisions)
        assert conn.scalar(select(t.request.c.extra_attempts).where(t.request.c.id == a)) == 1


def test_dependency_constraints_and_query_plans(case, make_project, make_request):
    from sqlalchemy.exc import IntegrityError

    from aegisflow.orchestration.relay import _NEEDS_WORK

    a, b, _ = case.ids
    foreign = make_request(make_project("other"))
    with case.engine.begin() as conn:
        for needed in (a, foreign):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    insert(t.request_dependency).values(
                        project_id=case.p, request_id=a, needs_request_id=needed, actor_id=case.owner
                    )
                )
        set_dependencies(conn, case.p, a, (b,), case.owner)
        plan = conn.scalars(text("EXPLAIN ANALYZE " + _NEEDS_WORK.text), {"limit": 50}).all()
        assert any("Execution Time" in line for line in plan)
        plan = conn.scalars(
            text(
                "EXPLAIN ANALYZE SELECT request_id FROM request_dependency "
                "WHERE project_id=:p AND needs_request_id=:r"
            ),
            {"p": case.p, "r": b},
        ).all()
        assert any("Execution Time" in line for line in plan)


def test_console_reads_old_and_new_decisions(case, client, signed_in):
    a = case.ids[0]
    with case.engine.begin() as conn:
        conn.execute(
            insert(t.manager_decision).values(
                project_id=case.p,
                request_id=a,
                id="legacy",
                code="extra_attempt",
                cause="temporary",
                action="granted",
                remaining_retries=1,
            )
        )
        authorize_extra_attempt(conn, row(conn, a), "job", "temporary", registry=REGISTRY, event_key="event")
    response = client.get(f"/api/v1/projects/{case.p}/snapshot", headers=signed_in)
    assert response.status_code == 200
    decisions = response.json()["managerDecisions"]
    assert len(decisions) == 2
    assert all(d["code"] == "extra_attempt" and d["action"] == "granted" for d in decisions)
    assert all("event_key" not in d and "rule" not in d for d in decisions)


def test_default_fake_git_is_marked_without_reading_clone(case):
    from aegisflow.execution.fake_repositories import handler

    a, b, _ = case.ids
    with case.engine.begin() as conn:
        binding = conn.execute(
            select(t.repository_binding).where(t.repository_binding.c.project_id == case.p)
        ).one()
        conn.execute(
            update(t.repository_profile)
            .where(t.repository_profile.c.project_id == case.p)
            .values(can_read=True, can_push=True, can_open_pr=True)
        )
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == case.p)
            .values(status="cloning")
        )
        conn.execute(
            insert(t.repository_operation).values(
                project_id=case.p,
                id="clone",
                repository_id=binding.id,
                action="clone",
                status="running",
                epoch=0,
                previous_status="registered",
            )
        )
        enqueue(
            conn, case.p, "repository.clone", "clone", {"repositoryId": binding.id, "operationId": "clone"}
        )
        handler(conn, conn.execute(select(t.outbox)).one(), AT)
        binding = conn.execute(
            select(t.repository_binding).where(t.repository_binding.c.project_id == case.p)
        ).one()
        assert binding.check_source == "simulated"
        assert binding.clone_path is not None
    case.put(a, (b,))
    with case.engine.begin() as conn:
        merge(conn, b)
    relay(case.engine, REGISTRY)
    with case.engine.connect() as conn:
        assert row(conn, a).base_sha == binding.remote_sha


def test_waiting_requests_do_not_crowd_out_recovery(case):
    a, b, c = case.ids
    case.put(a, (b,))
    with case.engine.begin() as conn:
        # c mất tin phát và mới hơn request đang chờ; mỗi nhịp chỉ lấy một request.
        conn.execute(update(t.request).where(t.request.c.id == b).values(status="paused"))
        conn.execute(update(t.request).where(t.request.c.id == a).values(updated_at=AT.replace(year=2020)))
        conn.execute(update(t.request).where(t.request.c.id == c).values(base_sha="a" * 40))
    redeliver(case.engine, REGISTRY, limit=1)
    with case.engine.connect() as conn:
        assert conn.scalars(select(t.stage_run.c.request_id)).all() == [c]
