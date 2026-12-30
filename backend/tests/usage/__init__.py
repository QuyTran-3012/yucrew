from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import DatabaseError
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables as t

NOW = datetime(2026, 12, 24, tzinfo=UTC)
LEDGER = ("reservation_fund", "reservation", "budget_fund", "tariff")


def fund_key(project, suffix="fund"):
    return ("g:" if project is None else f"p:{len(project)}:{project}:") + suffix


def fund(project=None, **over):
    values: dict[str, Any] = (
        dict(
            id="fund",
            scope="global_day" if project is None else "request",
            project_id=project,
            scope_key="key",
            period="2026-12-24" if project is None else None,
            limit_tokens=None,
            spent_tokens=0,
            held_tokens=0,
        )
        | over
    )
    return values | {"id": fund_key(values["project_id"], values["id"])}


def reservation(project, **over):
    return (
        dict(project_id=project, id="reservation", status="held", reserved_tokens=10, spent_tokens=0) | over
    )


def add(db, name, values):
    db.execute(insert(t.metadata.tables[name]).values(**values))


def rejected(db, name, values, constraint):
    with pytest.raises(IntegrityError) as error, db.begin_nested():
        add(db, name, values)
    assert isinstance(error.value.orig, DatabaseError)
    assert error.value.orig.diag.constraint_name == constraint


def populate_ledger(db):
    add(db, "project", dict(id="ledger-project", name="ledger"))
    add(db, "budget_fund", fund("ledger-project"))
    add(db, "reservation", reservation("ledger-project"))
    add(
        db,
        "reservation_fund",
        dict(
            project_id="ledger-project",
            reservation_id="reservation",
            fund_id=fund_key("ledger-project"),
            held_tokens=1,
            spent_tokens=0,
        ),
    )
    add(
        db,
        "tariff",
        dict(provider="fake", model="m", revision="v1", effective_from=NOW, currency="USD", prices={}),
    )
    for name in LEDGER:
        assert db.scalar(text(f"SELECT count(*) FROM {name}")) == 1


def assert_invariant(db):
    rows = db.execute(
        text("""
        SELECT f.id FROM budget_fund f LEFT JOIN reservation_fund r ON r.fund_id = f.id
        GROUP BY f.id HAVING f.held_tokens <> coalesce(sum(r.held_tokens), 0)
            OR f.spent_tokens <> coalesce(sum(r.spent_tokens), 0)
    """)
    ).all()
    assert rows == []
