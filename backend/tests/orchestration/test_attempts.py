from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import func, insert, select

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables
from aegisflow.orchestration.attempts import Grant, Refused, authorize_extra_attempt, cause_for, use_grant
from aegisflow.orchestration.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[3])


def locked(conn, project, request):
    return conn.execute(
        select(tables.request)
        .where(tables.request.c.project_id == project, tables.request.c.id == request)
        .with_for_update()
    ).one()


def grant(conn, project, request, job, cause, task_id=None):
    return authorize_extra_attempt(
        conn, locked(conn, project, request), job, cause, registry=REGISTRY, task_id=task_id, now=None
    )


def test_all_error_kinds_have_explicit_mapping():
    expected = {
        ErrorKind.TIMEOUT: "temporary",
        ErrorKind.CRASH: "temporary",
        ErrorKind.PREVIEW_UNAVAILABLE: "temporary",
        ErrorKind.ARTIFACT_INVALID: "temporary",
        ErrorKind.ENVIRONMENT_MISSING: None,
        ErrorKind.SCOPE_VIOLATION: "scope",
        ErrorKind.TEST_FAIL: "fix",
        ErrorKind.NO_CHANGE: "fix",
        ErrorKind.DESIGN_CHECK_FAIL: "design_check",
        ErrorKind.QA_FAIL: "browser_qa",
        ErrorKind.REVIEW_CHANGES: "review",
        ErrorKind.QUOTA: None,
        ErrorKind.AUTH: None,
        ErrorKind.BUDGET: None,
        ErrorKind.SANDBOX_VIOLATION: None,
        ErrorKind.SECURITY_BLOCKED: None,
        ErrorKind.DESIGN_DRIFT: None,
        ErrorKind.STALE_REVISION: None,
        ErrorKind.RECONCILIATION_REQUIRED: None,
    }
    assert set(expected) == set(ErrorKind)
    assert {kind: cause_for(kind) for kind in ErrorKind} == expected
    assert cause_for(None) is None


def test_no_change_uses_task_fix_budget():
    assert cause_for(ErrorKind("no_change")) == "fix"


def test_pending_grant_reused_and_decisions_recorded(engine, db, make_project, make_request):
    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        first = grant(conn, project, request, "1:-", "temporary")
        second = grant(conn, project, request, "1:-", "temporary")
        assert isinstance(first, Grant) and first == second
        assert conn.scalar(select(tables.request.c.extra_attempts).where(tables.request.c.id == request)) == 1
        assert conn.scalar(select(func.count()).select_from(tables.manager_decision)) == 2


def test_used_grant_and_new_stage_run_do_not_reset_limit(engine, db, make_project, make_request):
    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                request_id=request,
                id="run",
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="queued",
            )
        )
        first = grant(conn, project, request, "1:-", "temporary")
        assert isinstance(first, Grant)
        use_grant(conn, first, "run")
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                request_id=request,
                id="run-2",
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="queued",
            )
        )
        assert grant(conn, project, request, "1:-", "temporary") == Refused(reason="retry_limit")


def test_fix_limit_per_task_and_owner_excluded(engine, db, make_project, make_request):
    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.task).values(
                project_id=project,
                request_id=request,
                id="task",
                key="T",
                title="T",
                status="queued",
                revision=1,
                token_estimate=1,
            )
        )
        for i in range(2):
            assert isinstance(grant(conn, project, request, f"{i}:-", "fix", "task"), Grant)
        assert grant(conn, project, request, "2:-", "fix", "task") == Refused(reason="retry_limit")
        assert isinstance(grant(conn, project, request, "3:-", "owner"), Grant)
        assert conn.scalar(select(tables.request.c.extra_attempts).where(tables.request.c.id == request)) == 2
        assert (
            conn.scalar(
                select(func.count())
                .select_from(tables.retry_grant)
                .where(tables.retry_grant.c.cause == "owner")
            )
            == 1
        )


def test_owner_is_allowed_at_total_limit(engine, db, make_project, make_request):
    project = make_project("project")
    maximum = REGISTRY.workflows["feature"].max_extra_attempts_per_request
    request = make_request(project, extra_attempts=maximum)
    with engine.begin() as conn:
        assert grant(conn, project, request, "1:-", "temporary") == Refused(reason="retry_limit")
        assert isinstance(grant(conn, project, request, "1:-", "owner"), Grant)
        assert (
            conn.scalar(select(tables.request.c.extra_attempts).where(tables.request.c.id == request))
            == maximum
        )


def test_legacy_cli_switch_grant_counts_toward_total(engine, db, make_project, make_request):
    project = make_project("project")
    maximum = REGISTRY.workflows["feature"].max_extra_attempts_per_request
    request = make_request(project, extra_attempts=maximum)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.retry_grant).values(
                project_id=project,
                request_id=request,
                id="old-grant",
                logical_job="old",
                cause="cli_switch",
                ordinal=1,
            )
        )
        assert grant(conn, project, request, "new", "temporary") == Refused(reason="retry_limit")


def test_total_limit_holds_with_a_row_read_before_the_last_grant(engine, db, make_project, make_request):
    project = make_project("project")
    maximum = REGISTRY.workflows["feature"].max_extra_attempts_per_request
    request = make_request(project, extra_attempts=maximum - 1)
    with engine.begin() as conn:
        row = locked(conn, project, request)
        first = authorize_extra_attempt(conn, row, "1:-", "temporary", registry=REGISTRY)
        assert isinstance(first, Grant)
        second = authorize_extra_attempt(conn, row, "2:-", "temporary", registry=REGISTRY)
        assert second == Refused(reason="retry_limit")


def test_last_attempt_race(engine, db, make_project, make_request):
    project = make_project("project")
    for _ in range(20):
        request = make_request(
            project, extra_attempts=REGISTRY.workflows["feature"].max_extra_attempts_per_request - 1
        )
        barrier = Barrier(2, timeout=10)

        def run(job, barrier=barrier, request=request):
            with engine.begin() as conn:
                barrier.wait()
                return grant(conn, project, request, job, "temporary")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, ("1:-", "2:-")))
        assert sum(isinstance(result, Grant) for result in results) == 1
        assert sum(isinstance(result, Refused) and result.reason == "retry_limit" for result in results) == 1


@pytest.mark.parametrize(
    "cause,limit,scope",
    [
        ("temporary", 1, "job"),
        ("scope", 1, "job"),
        ("repro", 1, "job"),
        ("design_check", 2, "request"),
        ("browser_qa", 1, "request"),
        ("review", 1, "request"),
    ],
)
def test_per_cause_scope(engine, db, make_project, make_request, cause, limit, scope):
    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        for i in range(limit):
            job = f"{i}:-" if scope == "request" else "1:-"
            result = grant(conn, project, request, job, cause)
            assert isinstance(result, Grant)
            run_id = f"run-{i}"
            conn.execute(
                insert(tables.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=run_id,
                    stage_id=next(iter(REGISTRY.stages)),
                    scope="request",
                    revision=1,
                    status="queued",
                )
            )
            use_grant(conn, result, run_id)
        job = "9:-" if scope == "request" else "1:-"
        assert grant(conn, project, request, job, cause) == Refused(reason="retry_limit")
        if scope == "job":
            assert isinstance(grant(conn, project, request, "9:-", cause), Grant)


def test_unretryable_errors_are_refused_and_recorded(engine, db, make_project, make_request):
    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        for kind in (*[kind for kind in ErrorKind if cause_for(kind) is None], None):
            assert grant(conn, project, request, "1:-", cause_for(kind)) == Refused(reason="not_retryable")
        assert (
            conn.scalar(select(func.count()).select_from(tables.manager_decision))
            == sum(cause_for(k) is None for k in ErrorKind) + 1
        )
        assert conn.scalar(select(func.count()).select_from(tables.retry_grant)) == 0


def test_owner_grants_for_same_run_are_distinct_per_retry(engine, db, make_project, make_request):
    project = make_project("owner-retry")
    request = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                request_id=request,
                id="failed-run",
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="failed",
            )
        )

        def issue(key):
            return authorize_extra_attempt(
                conn, locked(conn, project, request), "failed-run", "owner", registry=REGISTRY, event_key=key
            )

        first = issue("owner-1")
        assert isinstance(first, Grant)
        assert issue("owner-1") == first
        second = issue("owner-2")
        assert isinstance(second, Grant) and second != first
        grants = conn.execute(
            select(tables.retry_grant)
            .where(tables.retry_grant.c.request_id == request)
            .order_by(tables.retry_grant.c.ordinal)
        ).all()
        assert [row.ordinal for row in grants] == [1, 2]
        assert all(row.stage_run_id is None for row in grants)
        assert conn.scalar(select(tables.request.c.extra_attempts).where(tables.request.c.id == request)) == 0
