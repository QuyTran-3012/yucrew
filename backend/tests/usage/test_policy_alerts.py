import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.usage.reserve import extend, mark_unknown, resolve, settle
from tests.api.conftest import *  # noqa: F403
from tests.usage import NOW, test_reserve
from tests.usage.test_policy_rows import change

call = test_reserve.call
run_seed = test_reserve.run_seed


@pytest.mark.parametrize("operation", ["extend", "settle", "resolve"])
def test_ledger_operations_use_active_alert_percent(db, call, operation):
    p, _, _, start = call
    start(100)
    change(db, p, tokens=1000, percent=30)
    if operation == "extend":
        extend(db, p, "call", 200, now=NOW)
        extend(db, p, "call", 1, now=NOW)
    elif operation == "settle":
        records = (test_reserve.record(input_total=300, output_total=0),)
        settle(db, p, "call", records, final=True, now=NOW)
        settle(db, p, "call", records, final=True, now=NOW)
    else:
        mark_unknown(db, p, "call", now=NOW)
        resolve(db, p, "call", 300, actor_id="owner", now=NOW)
    alerts = db.execute(select(t.event).where(t.event.c.type == "budget.alert")).all()
    assert [row.payload["percent"] for row in alerts] == [30]
    assert alerts[0].payload["scope"] == "project_day"


def test_change_recomputes_alert_and_preserves_spent_held(db, call):
    p, _, _, start = call
    start(800)
    change(db, p, tokens=1000, percent=80)
    first = db.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "project_day")).one()
    assert first.alerted_at == NOW
    change(db, p, revision=1, tokens=2000, percent=80)
    second = db.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "project_day")).one()
    assert second.alerted_at is None
    assert (second.spent_tokens, second.held_tokens) == (first.spent_tokens, first.held_tokens)
    change(db, p, revision=2, tokens=1000, percent=80)
    alerts = db.execute(select(t.event).where(t.event.c.type == "budget.alert")).all()
    assert len(alerts) == 2


def test_global_change_preserves_first_alert_time(db, call):
    from datetime import timedelta

    _, _, _, start = call
    start(800)
    change(db, None, tokens=1000, percent=80)
    change(db, None, revision=1, tokens=1000, percent=70, at=NOW + timedelta(seconds=1))
    fund = db.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "global_day")).one()
    assert fund.alerted_at == NOW
    assert (fund.spent_tokens, fund.held_tokens) == (0, 800)
