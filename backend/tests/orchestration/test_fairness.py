from datetime import UTC, datetime, timedelta

from sqlalchemy import event, text

from aegisflow.orchestration.fairness import rebalance


def _add(conn, project: str, count: int, *, status: str = "todo", scheduled_at=None) -> list[int]:
    return list(
        conn.scalars(
            text("""INSERT INTO procrastinate_jobs(queue_name, task_name, args, status, scheduled_at)
            SELECT 'stages', 'run_stage', jsonb_build_object('project_id', CAST(:project AS text)),
                   CAST(:status AS procrastinate_job_status), CAST(:scheduled AS timestamptz)
            FROM generate_series(1, :count) RETURNING id"""),
            {"project": project, "status": status, "scheduled": scheduled_at, "count": count},
        )
    )


def _fetch(conn) -> int | None:
    return conn.scalar(text("SELECT (procrastinate_fetch_job_v2(ARRAY['stages'], NULL)).id"))


def test_each_project_gets_a_turn_from_real_fetch(db, engine):
    a, b = "project-a", "project-b"
    with engine.begin() as conn:
        a_ids = _add(conn, a, 50)
        b_id = _add(conn, b, 1)[0]
        assert rebalance(conn) == 51
    with engine.begin() as conn:
        fetched = [_fetch(conn) for _ in range(3)]
    assert b_id in fetched
    assert fetched[0] == a_ids[0]


def test_running_work_counts_and_one_project_uses_all_slots(db, engine):
    a, b = "project-a", "project-b"
    with engine.begin() as conn:
        _add(conn, a, 2, status="doing")
        _add(conn, a, 50)
        b_id = _add(conn, b, 1)[0]
        rebalance(conn)
    with engine.begin() as conn:
        assert b_id in [_fetch(conn) for _ in range(3)]

    with engine.begin() as conn:
        conn.execute(text("TRUNCATE procrastinate_jobs RESTART IDENTITY CASCADE"))
        ids = _add(conn, a, 5)
        rebalance(conn)
        assert [_fetch(conn) for _ in range(3)] == ids[:3]


def test_three_projects_round_robin_and_new_connection_persists(db, engine):
    with engine.begin() as conn:
        ids = {p: _add(conn, p, 3) for p in ("a", "b", "c")}
        rebalance(conn)
    with engine.begin() as conn:
        fetched = [_fetch(conn) for _ in range(9)]
    assert {p: sum(job in ids[p] for job in fetched) for p in ids} == {"a": 3, "b": 3, "c": 3}


def test_only_due_waiting_jobs_change_and_second_call_is_noop(db, engine):
    future = datetime.now(UTC) + timedelta(hours=1)
    with engine.begin() as db:
        waiting = _add(db, "a", 2)
        later = _add(db, "a", 1, scheduled_at=future)[0]
        running = _add(db, "a", 1, status="doing")[0]
        done = db.scalar(
            text(
                "INSERT INTO procrastinate_jobs(queue_name, task_name, status, priority) "
                "VALUES ('stages', 'run_stage', 'succeeded', 7) RETURNING id"
            )
        )
        assert rebalance(db) == 2
        priorities = dict(db.execute(text("SELECT id, priority FROM procrastinate_jobs")).all())
        assert rebalance(db) == 0
    assert [priorities[i] for i in waiting] == [-2, -3]
    assert priorities[later] == priorities[running] == 0
    assert priorities[done] == 7
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE procrastinate_jobs SET scheduled_at = clock_timestamp() WHERE id = :id"),
            {"id": later},
        )
        assert rebalance(conn) == 1
        assert (
            conn.scalar(text("SELECT priority FROM procrastinate_jobs WHERE id = :id"), {"id": later}) == -4
        )


def test_locked_waiter_is_skipped(db, engine):
    with engine.connect() as locker:
        with engine.begin() as conn:
            _add(conn, "a", 2)
        tx = locker.begin()
        locker.execute(text("SELECT id FROM procrastinate_jobs ORDER BY id LIMIT 1 FOR UPDATE"))
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
            assert rebalance(conn) == 1
        tx.rollback()


def test_thousand_waiting_jobs_rebalanced_in_one_call(db, engine):
    with engine.begin() as conn:
        for project in range(20):
            _add(conn, f"p{project}", 50)
    started = datetime.now(UTC)
    statements = []

    def counted(*_args):
        statements.append(1)

    event.listen(engine, "before_cursor_execute", counted)
    with engine.begin() as conn:
        changed = rebalance(conn)
    event.remove(engine, "before_cursor_execute", counted)
    elapsed = (datetime.now(UTC) - started).total_seconds()
    print(f"rebalance 1000 jobs: {elapsed:.3f}s")
    assert changed == 1000
    assert len(statements) == 1
    assert elapsed < 1
