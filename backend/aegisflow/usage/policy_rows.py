"""Đọc và thay trần ngày, tuần tự hóa với việc tạo quỹ."""

from datetime import datetime

from sqlalchemy import Connection, func, insert, select, text, update

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.usage.policy import BudgetPolicy

# Khóa giao dịch trước quỹ: SHARED cho tạo/chuyển ngày, EXCLUSIVE cho đổi trần.
# Sau đó: repository_binding → global_day → project_day → request → task → stage
# → stage_run → attempt → reservation → bộ đếm event (cuối cùng).
# Không xin khóa này khi đã giữ bất kỳ khóa quỹ nào.
POLICY_LOCK = 70410012

ACTIVE_POLICY_SQL = """
SELECT g.day_tokens AS global_tokens, p.day_tokens AS project_tokens,
       COALESCE(p.alert_percent, g.alert_percent) AS alert_percent
FROM (SELECT 1) seed
LEFT JOIN LATERAL (
 SELECT day_tokens, alert_percent FROM budget_policy
 WHERE project_id IS NULL ORDER BY revision DESC LIMIT 1
) g ON true
LEFT JOIN LATERAL (
 SELECT day_tokens, alert_percent FROM budget_policy
 WHERE project_id = :project_id ORDER BY revision DESC LIMIT 1
) p ON true
"""


def policy_lock(conn: Connection, *, exclusive: bool = False) -> None:
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    conn.execute(text(f"SELECT {function}(:key)"), {"key": POLICY_LOCK})


def active_policies(
    conn: Connection, defaults: BudgetPolicy, project_ids: tuple[str | None, ...]
) -> dict[str | None, BudgetPolicy]:
    """Đọc nhiều project bằng cùng truy vấn và quy tắc với trang chi phí."""
    query = "SELECT ids.project_id, policy.*, zone.value #>> '{}' AS timezone "
    query += "FROM unnest(CAST(:ids AS text[])) ids(project_id) "
    query += "LEFT JOIN safe_setting zone ON zone.key = 'timezone' "
    query += "CROSS JOIN LATERAL (" + ACTIVE_POLICY_SQL.replace(":project_id", "ids.project_id") + ") policy"
    return {
        row.project_id: defaults.model_copy(
            update={
                "timezone": row.timezone if row.timezone is not None else defaults.timezone,
                "global_day_tokens": row.global_tokens
                if row.global_tokens is not None
                else defaults.global_day_tokens,
                "project_day_tokens": row.project_tokens
                if row.project_tokens is not None
                else defaults.project_day_tokens,
                "alert_percent": row.alert_percent
                if row.alert_percent is not None
                else defaults.alert_percent,
            }
        )
        for row in conn.execute(text(query), {"ids": list(project_ids)})
    }


def active_policy(conn: Connection, defaults: BudgetPolicy, project_id: str | None) -> BudgetPolicy:
    return active_policies(conn, defaults, (project_id,))[project_id]


class PolicyConflict(RuntimeError):
    """Revision đã thay đổi; bên gọi phải đọc lại."""


class PolicyChange(Contract):
    revision: int
    before: int
    after: int
    spent: int
    held: int


def change_limit(
    conn: Connection,
    defaults: BudgetPolicy,
    *,
    project_id: str | None,
    day_tokens: int,
    alert_percent: int,
    reason: str,
    expected_revision: int,
    actor_id: str,
    command_key: str | None = None,
    now: datetime | None = None,
) -> PolicyChange:
    from aegisflow.usage.alerts import _alerts
    from aegisflow.usage.funds import day_fund, lock_rows, time_of
    from aegisflow.usage.policy import day_of

    if (
        type(day_tokens) is not int
        or day_tokens <= 0
        or type(alert_percent) is not int
        or not 1 <= alert_percent <= 100
        or type(expected_revision) is not int
        or expected_revision < 0
        or not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > 500
    ):
        raise ValueError("invalid budget policy")
    policy_lock(conn, exclusive=True)
    at = time_of(conn, now)
    current = conn.execute(
        select(t.budget_policy.c.revision)
        .where(t.budget_policy.c.project_id.is_not_distinct_from(project_id))
        .order_by(t.budget_policy.c.revision.desc())
        .limit(1)
    ).scalar_one_or_none()
    if (current if current is not None else 0) != expected_revision:
        raise PolicyConflict("budget policy revision conflict")
    before_policy = active_policy(conn, defaults, project_id)
    fund = lock_rows(conn, (day_fund(project_id, day_of(before_policy, at), before_policy),), create=True)[0]
    conn.execute(
        insert(t.budget_policy).values(
            project_id=project_id,
            revision=expected_revision + 1,
            day_tokens=day_tokens,
            alert_percent=alert_percent,
            reason=reason,
            actor_id=actor_id,
            command_key=command_key,
            created_at=at,
        )
    )
    conn.execute(update(t.budget_fund).where(t.budget_fund.c.id == fund.id).values(limit_tokens=day_tokens))
    if project_id is None:
        above = (fund.spent_tokens + fund.held_tokens) * 100 >= day_tokens * alert_percent
        conn.execute(
            update(t.budget_fund)
            .where(t.budget_fund.c.id == fund.id)
            .values(alerted_at=func.coalesce(t.budget_fund.c.alerted_at, at) if above else None)
        )
    else:
        _alerts(conn, (fund,), alert_percent, at)
    result = PolicyChange(
        revision=expected_revision + 1,
        before=fund.limit_tokens
        if fund.limit_tokens is not None
        else (before_policy.global_day_tokens if project_id is None else before_policy.project_day_tokens),
        after=day_tokens,
        spent=fund.spent_tokens,
        held=fund.held_tokens,
    )
    numbers = {
        "revision": result.revision,
        "before": result.before,
        "after": result.after,
        "spent": result.spent,
        "held": result.held,
        "alertPercentBefore": before_policy.alert_percent,
        "alertPercentAfter": alert_percent,
    }
    if project_id is None:
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor_id, project_id=None, action="budget.policy_changed", detail=numbers, at=at
            )
        )
    else:
        append_event(conn, project_id, "budget.policy_changed", numbers, actor_id=actor_id)
    return result
