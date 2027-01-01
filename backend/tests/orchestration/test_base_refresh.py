"""Làm mới base trước relay, kể cả khi hai worker tranh cùng kho."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import delete, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.git import run_git
from aegisflow.delivery.transport import Transport, TransportFailed
from tests.delivery.test_transport import Lab
from tests.orchestration.conftest import REGISTRY


@pytest.fixture
def case(engine, db, make_project, make_request, bind_repository, tmp_path):
    at = datetime.now(UTC)
    project = make_project("base-refresh")
    request = make_request(project, created_at=at)
    lab = Lab(tmp_path)
    old = lab.commit(lab.target, "old")
    tip = lab.commit(lab.target, "new", old)
    run_git(lab.target, "update-ref", "refs/heads/main", tip)
    repo = bind_repository(
        project,
        identity="https://github.com/example/repo",
        remote_sha=old,
        clone_path=str(lab.clone),
    )
    save_token(tmp_path, credential_ref(project, repo), "gh" + "s_" + "x" * 30)
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=project,
                topic="request.submitted",
                dedupe_key="refresh-request",
                payload={"request_id": request},
            )
        )
    calls = []
    hook = [lambda: None]

    def fetch(*args, **_):
        calls.append(1)
        hook[0]()
        return lab.transport.fetch(*args)

    def run(**kwargs):
        from aegisflow.orchestration.base_refresh import refresh_one

        return refresh_one(
            engine,
            data_dir=tmp_path,
            now=at,
            transport_for=lambda _: cast(Transport, SimpleNamespace(fetch=fetch)),
            **kwargs,
        )

    def binding():
        with engine.connect() as conn:
            return conn.execute(select(t.repository_binding).where(t.repository_binding.c.id == repo)).one()

    return SimpleNamespace(
        project=project,
        request=request,
        repo=repo,
        at=at,
        old=old,
        tip=tip,
        run=run,
        binding=binding,
        hook=hook,
        calls=calls,
        lab=lab,
        root=tmp_path,
    )


def test_refresh_is_before_base_and_copies_evidence(engine, case):
    from aegisflow.orchestration.relay import relay

    assert case.run()
    assert relay(engine, REGISTRY, follow_base=True)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == case.request)).one()
        graph = conn.execute(select(t.code_graph)).one()
        assert (graph.repository_id, graph.commit_sha, graph.reason, graph.state) == (
            case.repo,
            case.tip,
            "base_moved",
            "queued",
        )
    assert row.base_sha == case.tip
    assert row.base_fetched_at == case.at
    assert row.base_refresh_error is None
    assert case.binding().remote_fetched_at == case.at
    assert not case.run()


def test_network_failure_retries_then_uses_stored_commit(engine, case):
    from aegisflow.orchestration.relay import relay

    def fail():
        raise TransportFailed("network_failed")

    case.hook[0] = fail
    assert case.run()
    assert len(case.calls) == 3
    assert not case.run()
    assert relay(engine, REGISTRY, follow_base=True)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == case.request)).one()
    assert row.base_sha == case.old
    assert row.base_fetched_at is None
    assert row.base_refresh_error == "network_failed"
    assert case.binding().refreshed_at == case.at
    assert case.binding().remote_fetched_at is None


def test_two_requests_share_one_finished_fetch(engine, case, make_request):
    second = make_request(case.project, created_at=case.at)
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=case.project,
                topic="request.submitted",
                dedupe_key="second",
                payload={"request_id": second},
            )
        )

    def unlocked():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
            conn.execute(select(t.request).where(t.request.c.id == second).with_for_update()).one()
            conn.execute(
                select(t.repository_binding).where(t.repository_binding.c.id == case.repo).with_for_update()
            ).one()
            assert not conn.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE "
                    "datname = current_database() AND pid <> pg_backend_pid() "
                    "AND state = 'idle in transaction')"
                )
            )

    case.hook[0] = unlocked
    assert case.run()
    assert not case.run()
    from aegisflow.orchestration.relay import relay

    assert relay(engine, REGISTRY, follow_base=True) == 4
    with engine.connect() as conn:
        rows = conn.execute(select(t.request).where(t.request.c.project_id == case.project)).all()
    assert len(rows) == 2
    assert all(row.base_sha == case.tip and row.base_fetched_at == case.at for row in rows)
    assert len(case.calls) == 1


def test_concurrent_submissions_use_one_fetch(engine, case, make_request):
    second = make_request(case.project, created_at=case.at)
    with engine.begin() as conn:
        conn.execute(delete(t.outbox).where(t.outbox.c.project_id == case.project))
    barrier = Barrier(2, timeout=5)

    def submit(request_id):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            barrier.wait()
            conn.execute(
                insert(t.outbox).values(
                    project_id=case.project,
                    topic="request.submitted",
                    dedupe_key="concurrent:" + request_id,
                    payload={"request_id": request_id},
                )
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(submit, (case.request, second)))
    assert case.run()
    assert not case.run()
    from aegisflow.orchestration.relay import relay

    assert relay(engine, REGISTRY, follow_base=True) == 4
    with engine.connect() as conn:
        rows = conn.execute(select(t.request).where(t.request.c.project_id == case.project)).all()
    assert len(rows) == 2
    assert all(row.base_sha == case.tip and row.base_fetched_at == case.at for row in rows)
    assert len(case.calls) == 1


@pytest.mark.parametrize("change", ["archived", "disabled", "epoch"])
def test_changed_binding_during_network_writes_nothing(engine, case, change):
    def changed():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
            values = {"epoch": 1} if change == "epoch" else {"status": change}
            if change == "archived":
                values["archived_at"] = case.at
            conn.execute(
                update(t.repository_binding).where(t.repository_binding.c.id == case.repo).values(**values)
            )

    case.hook[0] = changed
    assert not case.run()
    row = case.binding()
    assert row.remote_sha == case.old
    assert row.refreshed_at is None
    assert row.remote_fetched_at is None
    assert row.refresh_error is None


def test_worker_stops_during_retry_wait_writes_nothing(engine, case, monkeypatch):
    from aegisflow.delivery import repositories

    stopped, waiting = Event(), Event()

    def fail():
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == case.repo)
                )
                == case.old
            )
        raise TransportFailed("network_failed")

    original = repositories._wait_retry

    def wait(delay, stop):
        def observed_stop():
            waiting.set()
            return stop()

        return original(delay, observed_stop)

    case.hook[0] = fail
    monkeypatch.setattr("aegisflow.delivery.repositories._wait_retry", wait)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(case.run, stop=stopped.is_set)
        assert waiting.wait(5)
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == case.repo)
                )
                == case.old
            )
        stopped.set()
        assert not future.result(timeout=5)
    assert len(case.calls) == 1
    assert case.binding().refreshed_at is None
    assert case.binding().remote_sha == case.old


def test_two_workers_fetch_once(engine, case):
    entered, release = Event(), Event()

    def wait():
        entered.set()
        assert release.wait(5)

    case.hook[0] = wait
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(case.run)
        assert entered.wait(5)
        try:
            assert pool.submit(case.run).result(timeout=3) is False
        finally:
            release.set()
        assert first.result(timeout=5)
    assert len(case.calls) == 1


def test_already_based_request_is_not_refreshed(engine, case):
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == case.request).values(base_sha=case.old))
    assert not case.run()
    assert not case.calls


def test_freshness_window_and_at_most_one_repository(
    engine, case, make_project, make_request, bind_repository
):
    from aegisflow.orchestration.base_refresh import refresh_one

    second_project = make_project("second-refresh")
    second = make_request(second_project, created_at=case.at)
    second_repo = bind_repository(
        second_project,
        identity="https://github.com/example/second",
        clone_path=str(case.lab.clone),
        remote_sha=case.old,
    )
    save_token(case.root, credential_ref(second_project, second_repo), "gh" + "s_" + "y" * 30)
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=second_project,
                topic="request.advance",
                dedupe_key="other",
                payload={"request_id": second},
            )
        )
    assert case.run()
    assert len(case.calls) == 1
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.repository_binding.c.refreshed_at).where(
                    t.repository_binding.c.project_id == second_project
                )
            )
            is None
        )
    assert case.run()
    assert len(case.calls) == 2
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == second_repo)
            )
            == case.tip
        )
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == second).values(draft=True))
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == case.repo)
            .values(refreshed_at=case.at - timedelta(seconds=61))
        )
    assert case.run()
    assert len(case.calls) == 3
    assert not refresh_one(engine, data_dir=case.root, enabled=False)


def test_unknown_error_is_reduced_to_safe_code(case):
    def fail():
        raise TransportFailed("untrusted response")

    case.hook[0] = fail
    assert case.run()
    assert case.binding().refresh_error == "refresh_failed"


def test_busy_repository_does_not_block_another_binding(
    engine, case, make_project, make_request, bind_repository
):
    from aegisflow.delivery.locks import repository_lock

    project = make_project("unblocked-refresh")
    request = make_request(project, created_at=case.at)
    repo = bind_repository(
        project,
        identity="https://github.com/example/other",
        clone_path=str(case.lab.clone),
        remote_sha=case.old,
    )
    save_token(case.root, credential_ref(project, repo), "gh" + "s_" + "z" * 30)
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=project,
                topic="request.submitted",
                dedupe_key="unblocked",
                payload={"request_id": request},
            )
        )
    with repository_lock(engine, case.repo) as acquired:
        assert acquired
        assert case.run()
    assert len(case.calls) == 1
    assert case.binding().refreshed_at is None
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == repo))
            == case.tip
        )


def test_read_succeeds_on_third_attempt(case):
    def transient():
        if len(case.calls) < 3:
            raise TransportFailed("network_failed")

    case.hook[0] = transient
    assert case.run()
    assert len(case.calls) == 3
    assert case.binding().remote_sha == case.tip
    assert case.binding().refresh_error is None
    assert run_git(case.lab.clone, "rev-parse", "refs/aegisflow/remote/main").decode().strip() == case.tip


def test_request_creation_window_can_require_another_refresh(engine, case):
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == case.repo)
            .values(refreshed_at=case.at)
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == case.request)
            .values(created_at=case.at + timedelta(seconds=120))
        )
    assert case.run()
    assert len(case.calls) == 1


@pytest.mark.parametrize("simulated", [False, True])
def test_manual_fetch_records_confirmation_time_only_for_real_operations(engine, case, simulated):
    from aegisflow.api.repository_results import GitResult, complete_operation
    from aegisflow.contracts.repositories import RepositoryPermissions

    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == case.repo)
            .values(status="syncing")
        )
        conn.execute(
            insert(t.repository_operation).values(
                project_id=case.project,
                id="manual",
                repository_id=case.repo,
                action="sync",
                status="running",
                epoch=0,
                previous_status="ready",
            )
        )
        complete_operation(
            conn,
            case.project,
            "manual",
            GitResult(
                ok=True,
                remote_sha=case.tip,
                permissions=RepositoryPermissions(can_read=True, can_push=False, can_open_pr=False),
            ),
            now=case.at,
            simulated=simulated,
        )
    assert case.binding().remote_fetched_at == (None if simulated else case.at)


def test_candidate_query_has_a_real_explain_analyze(engine, case, tmp_path):
    import json

    from aegisflow.orchestration.base_refresh import candidates

    statement = candidates(case.at).compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
    with engine.connect() as conn:
        plan = conn.scalar(text("EXPLAIN (ANALYZE, FORMAT JSON) " + str(statement)))
    assert plan[0]["Plan"]["Actual Rows"] == 1
    (tmp_path / "base-refresh-explain.json").write_text(json.dumps(plan, indent=2))


def test_invalid_fetch_receipt_keeps_the_known_commit(case, monkeypatch):
    monkeypatch.setattr(case.lab.transport, "fetch", lambda *args: "invalid receipt")
    assert case.run()
    assert case.binding().remote_sha == case.old
    assert case.binding().refresh_error == "refresh_failed"
    assert case.binding().remote_fetched_at is None


def test_later_delivery_fetch_updates_the_time_of_the_stored_commit(engine, case):
    from aegisflow.execution.pr_stage import _store_tip

    old_time = case.at - timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == case.repo)
            .values(remote_fetched_at=old_time)
        )
    assert _store_tip(engine, case.binding(), case.tip)
    binding = case.binding()
    assert binding.remote_sha == case.tip
    assert binding.remote_fetched_at > old_time


def test_dependency_fetch_updates_the_time_of_the_stored_commit(engine, case, make_request, owner):
    from aegisflow.orchestration.dependencies import sync_waiting

    old_time = case.at - timedelta(days=1)
    needed = make_request(case.project, status="merged", merge={"sha": case.tip})
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == case.repo)
            .values(remote_fetched_at=old_time)
        )
        conn.execute(
            insert(t.request_dependency).values(
                project_id=case.project, request_id=case.request, needs_request_id=needed, actor_id=owner
            )
        )
    cycle = SimpleNamespace(
        engine=engine,
        clock=lambda: 100,
        checked={},
        resources=lambda *_: (None, case.lab.transport, case.lab.clone),
        defer=lambda *_: pytest.fail("dependency fetch failed"),
    )
    assert sync_waiting(cycle)
    binding = case.binding()
    assert binding.remote_sha == case.tip
    assert binding.remote_fetched_at > old_time
