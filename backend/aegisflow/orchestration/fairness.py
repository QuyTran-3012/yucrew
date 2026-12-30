"""Cân lượt lấy job giữa các project."""

from sqlalchemy import Connection, text


def rebalance(conn: Connection) -> int:
    """Gán priority cho các job stages đang chờ và đã đến hạn."""
    return (
        conn.scalar(
            text("""
        WITH running AS (
            SELECT args->>'project_id' AS project_id, count(*) AS running_count
            FROM procrastinate_jobs
            WHERE queue_name = 'stages' AND status = 'doing'
            GROUP BY args->>'project_id'
        ), ranked AS (
            SELECT id, args->>'project_id' AS project_id,
                   row_number() OVER (PARTITION BY args->>'project_id' ORDER BY id) AS place
            FROM procrastinate_jobs
            WHERE queue_name = 'stages' AND status = 'todo'
              AND (scheduled_at IS NULL OR scheduled_at <= clock_timestamp())
        ), desired AS (
            SELECT ranked.id,
                   -((coalesce(running.running_count, 0) + ranked.place)::integer) AS priority
            FROM ranked LEFT JOIN running USING (project_id)
        ), locked AS (
            SELECT jobs.id, desired.priority
            FROM procrastinate_jobs AS jobs JOIN desired USING (id)
            WHERE jobs.priority <> desired.priority
            FOR UPDATE OF jobs SKIP LOCKED
        ), changed AS (
            UPDATE procrastinate_jobs AS jobs
            SET priority = locked.priority
            FROM locked
            WHERE jobs.id = locked.id
            RETURNING jobs.id
        )
        SELECT count(*) FROM changed
        """)
        )
        or 0
    )
