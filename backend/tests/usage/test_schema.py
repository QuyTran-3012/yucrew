from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables as t
from aegisflow.db.migrate import migrate
from tests.api.conftest import *  # noqa: F403
from tests.orchestration import conftest as orchestration
from tests.usage import LEDGER, add, fund, fund_key, populate_ledger, rejected, reservation

run_seed = orchestration.run_seed

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def test_upgrade_from_0002_preserves_rows(engine):
    with engine.begin() as db:
        db.execute(text("CREATE SCHEMA ledger_upgrade"))
        db.execute(text("SET LOCAL search_path TO ledger_upgrade"))
        migrate(db, "0002_orchestration")
        db.execute(text("INSERT INTO project (id, name) VALUES ('p', 'P')"))
        db.execute(
            text(
                "INSERT INTO request (project_id,id,key,title,workflow,status) "
                "VALUES ('p','r','R','R','feature','planning')"
            )
        )
        # Stage lấy từ registry thay vì ghi cứng danh sách.
        from tests.orchestration.conftest import REGISTRY

        stage = REGISTRY.workflows["feature"].planning[0]
        db.execute(
            text(
                "INSERT INTO stage_run (project_id,id,request_id,stage_id,scope,revision,status) "
                "VALUES ('p','s','r',:stage,'request',1,'running')"
            ),
            {"stage": stage},
        )
        db.execute(
            text(
                "INSERT INTO attempt (project_id,id,request_id,stage_run_id,generation,policy_epoch) "
                "VALUES ('p','a','r','s',0,0)"
            )
        )
        db.execute(
            text(
                "INSERT INTO usage_record (project_id,id,attempt_id,provider,payload) "
                "VALUES ('p','u','a','fake','{}')"
            )
        )
        before = {
            name: db.execute(text(f"SELECT * FROM {name}")).all()
            for name in ("project", "request", "stage_run", "attempt", "usage_record")
        }
        migrate(db)
        for name, rows in before.items():
            columns = tuple(rows[0]._mapping)
            assert db.execute(text(f"SELECT {', '.join(columns)} FROM {name}")).all() == rows
        assert db.execute(
            text("SELECT reservation_id,parent_id,adapter_namespace,adapter_call_key FROM usage_record")
        ).one() == (None, None, None, None)
        db.execute(text("SET LOCAL search_path TO public"))
        db.execute(text("DROP SCHEMA ledger_upgrade CASCADE"))


@pytest.mark.parametrize(
    ("over", "check"),
    [
        ({"scope": "invalid"}, "scope"),
        ({"project_id": None}, "project_scope"),
        ({"scope": "global_day", "period": "2026-12-24"}, "project_scope"),
        ({"scope": "project_day"}, "period_scope"),
        ({"period": "2026-12-24"}, "period_scope"),
        ({"spent_tokens": -1}, "counters"),
        ({"held_tokens": -1}, "counters"),
        ({"limit_tokens": 0}, "limit_tokens"),
        ({"limit_tokens": -1}, "limit_tokens"),
    ],
)
def test_fund_checks(db, make_project, over, check):
    rejected(db, "budget_fund", fund(make_project("p"), **over), f"ck_budget_fund_{check}")


@pytest.mark.parametrize("global_scope", [False, True])
def test_fund_identity_treats_nulls_as_equal(db, make_project, global_scope):
    values = fund(None if global_scope else make_project("p"))
    add(db, "budget_fund", values)
    rejected(
        db,
        "budget_fund",
        values | {"id": fund_key(values["project_id"], "duplicate")},
        "uq_budget_fund_scope_project_id_scope_key_period",
    )


def test_fund_primary_key_and_project_fk(db, make_project):
    values = fund(make_project("p"))
    add(db, "budget_fund", values)
    rejected(db, "budget_fund", values | {"scope_key": "other"}, "pk_budget_fund")
    rejected(
        db,
        "budget_fund",
        values | {"id": fund_key("missing", "other"), "project_id": "missing"},
        "fk_budget_fund_project_id",
    )


def test_funds_accept_all_scopes_and_real_overrun(db, make_project):
    p = make_project("p")
    for scope in ("global_day", "project_day", "request", "task", "stage"):
        values = fund(
            None if scope == "global_day" else p,
            id=scope,
            scope=scope,
            period="2026-12-24" if scope.endswith("day") else None,
            limit_tokens=1,
            spent_tokens=2**32,
            held_tokens=2**32,
        )
        add(db, "budget_fund", values)


@pytest.mark.parametrize(
    ("over", "check"),
    [
        ({"status": "invalid"}, "status"),
        ({"status": "settled"}, "settled_at"),
        ({"status": "pending"}, "pending_since"),
        ({"reserved_tokens": 0}, "reserved_tokens"),
        ({"reserved_tokens": -1}, "reserved_tokens"),
        ({"spent_tokens": -1}, "spent_tokens"),
    ],
)
def test_reservation_checks(db, make_project, over, check):
    rejected(db, "reservation", reservation(make_project("p"), **over), f"ck_reservation_{check}")


def test_reservations_allow_outside_request_and_valid_statuses(db, make_project):
    p = make_project("p")
    for status in ("held", "pending", "settled"):
        add(
            db,
            "reservation",
            reservation(
                p,
                id=status,
                status=status,
                reserved_tokens=2**32,
                spent_tokens=2**32,
                pending_since=NOW if status == "pending" else None,
                settled_at=NOW if status == "settled" else None,
            ),
        )


@pytest.mark.parametrize("column", ["request_id", "attempt_id", "parent_id"])
def test_reservation_references_stay_in_project(db, run_seed, column):
    p, r, s = run_seed()
    other, _, _ = run_seed()
    add(
        db,
        "attempt",
        dict(project_id=p, request_id=r, stage_run_id=s, id="attempt", generation=0, policy_epoch=0),
    )
    add(db, "reservation", reservation(p))
    target = {"request_id": r, "attempt_id": "attempt", "parent_id": "reservation"}[column]
    rejected(
        db,
        "reservation",
        reservation(other, id="wrong", **{column: target}),
        f"fk_reservation_project_id_{column}",
    )
    rejected(
        db,
        "reservation",
        reservation(other, id="missing-reference", **{column: "missing"}),
        f"fk_reservation_project_id_{column}",
    )


def test_one_main_reservation_per_attempt_and_children(db, run_seed):
    p, r, s = run_seed()
    add(
        db,
        "attempt",
        dict(project_id=p, request_id=r, stage_run_id=s, id="attempt", generation=0, policy_epoch=0),
    )
    values = reservation(p, request_id=r, attempt_id="attempt")
    add(db, "reservation", values)
    rejected(db, "reservation", values | {"id": "duplicate"}, "uq_reservation_main_attempt")
    for id_ in ("child-one", "child-two"):
        add(db, "reservation", values | {"id": id_, "parent_id": "reservation"})
    rejected(db, "reservation", reservation(p), "pk_reservation")
    rejected(db, "reservation", reservation("missing"), "fk_reservation_project_id")


@pytest.mark.parametrize("column", ["held_tokens", "spent_tokens"])
def test_reservation_fund_counters(db, make_project, column):
    p = make_project("p")
    add(db, "budget_fund", fund(p))
    add(db, "reservation", reservation(p))
    rejected(
        db,
        "reservation_fund",
        dict(project_id=p, reservation_id="reservation", fund_id=fund_key(p), held_tokens=0, spent_tokens=0)
        | {column: -1},
        "ck_reservation_fund_counters",
    )


def test_reservation_fund_identity_and_references(db, make_project):
    p, other = make_project("p"), make_project("other")
    add(db, "budget_fund", fund(p))
    add(db, "reservation", reservation(p))
    values = dict(
        project_id=p, reservation_id="reservation", fund_id=fund_key(p), held_tokens=2**32, spent_tokens=2**32
    )
    add(db, "reservation_fund", values)
    rejected(db, "reservation_fund", values, "pk_reservation_fund")
    add(db, "reservation", reservation(p, id="second"))
    add(db, "budget_fund", fund(other))
    rejected(
        db,
        "reservation_fund",
        values | {"project_id": other, "reservation_id": "second", "fund_id": fund_key(other)},
        "fk_reservation_fund_project_id_reservation_id",
    )
    rejected(
        db,
        "reservation_fund",
        values | {"reservation_id": "missing"},
        "fk_reservation_fund_project_id_reservation_id",
    )
    rejected(
        db, "reservation_fund", values | {"fund_id": fund_key(p, "missing")}, "fk_reservation_fund_fund_id"
    )


@pytest.mark.parametrize("currency", ["usd", "US", "USDD", "12A", "USD\n"])
def test_tariff_currency(db, currency):
    rejected(
        db,
        "tariff",
        dict(provider="fake", model="m", revision="v1", effective_from=NOW, currency=currency, prices={}),
        "ck_tariff_currency",
    )


def test_tariff_key_and_prices(db):
    values = dict(
        provider="fake", model="m", revision="v1", effective_from=NOW, currency="USD", prices={"input": "0.1"}
    )
    add(db, "tariff", values)
    rejected(db, "tariff", values, "pk_tariff")
    add(db, "tariff", values | {"revision": "v2"})
    assert db.scalar(select(t.tariff.c.prices).where(t.tariff.c.revision == "v1")) == values["prices"]


def test_usage_adapter_identity_is_partial_and_preserves_old_unique(db, run_seed):
    p, r, s = run_seed()
    add(db, "attempt", dict(project_id=p, request_id=r, stage_run_id=s, id="a", generation=0, policy_epoch=0))
    values = dict(
        project_id=p,
        id="u",
        attempt_id="a",
        provider="fake",
        payload={},
        adapter_namespace="adapter",
        adapter_call_key="call",
    )
    add(db, "usage_record", values)
    rejected(db, "usage_record", values | {"id": "duplicate"}, "uq_usage_record_adapter_call")
    for i, pair in enumerate(((None, "call"), ("adapter", None), (None, None))):
        for j in range(2):
            add(
                db,
                "usage_record",
                values | dict(id=f"u-{i}-{j}", adapter_namespace=pair[0], adapter_call_key=pair[1]),
            )
    old = values | dict(id="old", adapter_call_key="old", source_namespace="ns", provider_call_id="c")
    add(db, "usage_record", old)
    rejected(
        db,
        "usage_record",
        old | dict(id="old-duplicate", adapter_call_key="different"),
        "uq_usage_record_provider_source_namespace_provider_call_id",
    )


@pytest.mark.parametrize("column", ["reservation_id", "parent_id"])
def test_usage_new_references_stay_in_project(db, run_seed, column):
    p, r, s = run_seed()
    other, other_r, other_s = run_seed()
    for project, request, stage in ((p, r, s), (other, other_r, other_s)):
        add(
            db,
            "attempt",
            dict(
                project_id=project,
                request_id=request,
                stage_run_id=stage,
                id="a",
                generation=0,
                policy_epoch=0,
            ),
        )
    add(db, "reservation", reservation(other))
    values = dict(project_id=other, id="parent", attempt_id="a", provider="fake", payload={})
    add(db, "usage_record", values)
    target = "reservation" if column == "reservation_id" else "parent"
    rejected(
        db,
        "usage_record",
        values | {"project_id": p, "id": "wrong", column: target},
        f"fk_usage_record_project_id_{column}",
    )
    rejected(
        db,
        "usage_record",
        values | {"id": "missing-reference", column: "missing"},
        f"fk_usage_record_project_id_{column}",
    )
    add(db, "usage_record", values | {"id": "child", column: target})


def test_reservation_fund_rejects_another_projects_fund(db, make_project):
    p, other = make_project("p"), make_project("other")
    add(db, "budget_fund", fund(other))
    add(db, "reservation", reservation(p))
    with pytest.raises(IntegrityError), db.begin_nested():
        add(
            db,
            "reservation_fund",
            dict(
                project_id=p,
                reservation_id="reservation",
                fund_id=fund_key(other),
                held_tokens=1,
                spent_tokens=0,
            ),
        )


def test_reservation_fund_accepts_global_fund(db, make_project):
    p = make_project("p")
    add(db, "budget_fund", fund())
    add(db, "reservation", reservation(p))
    add(
        db,
        "reservation_fund",
        dict(
            project_id=p, reservation_id="reservation", fund_id=fund_key(None), held_tokens=1, spent_tokens=0
        ),
    )


def test_db_fixture_clears_ledger(engine, request):
    with engine.begin() as db:
        db.execute(text("TRUNCATE project, tariff CASCADE"))
        populate_ledger(db)
    db = request.getfixturevalue("db")
    for name in LEDGER:
        assert db.scalar(text(f"SELECT count(*) FROM {name}")) == 0


def test_reset_clears_ledger(engine, db, tmp_path):
    from aegisflow.testing.faults import reset

    with engine.begin() as conn:
        populate_ledger(conn)
    reset(engine, tmp_path)
    with engine.connect() as conn:
        for name in LEDGER:
            assert conn.scalar(text(f"SELECT count(*) FROM {name}")) == 0


def test_ledger_query_indexes(db):
    expected = {
        "budget_fund": {"ix_budget_fund_project_id_period": ["project_id", "period"]},
        "reservation": {
            "ix_reservation_pending_since": ["pending_since"],
            "ix_reservation_project_id_attempt_id": ["project_id", "attempt_id"],
            "ix_reservation_project_id_request_id": ["project_id", "request_id"],
        },
    }
    for table, indexes in expected.items():
        actual = {i["name"]: i for i in inspect(db).get_indexes(table)}
        for name, columns in indexes.items():
            assert actual[name]["column_names"] == columns
            if name == "ix_reservation_pending_since":
                assert actual[name]["dialect_options"]["postgresql_where"] == "(status = 'pending'::text)"


@pytest.mark.parametrize("project", [None, "p", "g:", "p:1:p:child"])
def test_fund_id_cannot_disguise_its_project(db, project):
    if project is not None:
        add(db, "project", dict(id=project, name="p"))
    wrong_owner = "other" if project is None else None
    rejected(db, "budget_fund", fund(project) | {"id": fund_key(wrong_owner)}, "ck_budget_fund_owner")


@pytest.mark.parametrize("project,other", [("p", "p:child"), ("g:", "p"), ("", "p")])
def test_fund_project_prefix_cannot_be_confused(db, project, other):
    for p in (project, other):
        add(db, "project", dict(id=p, name="p"))
    add(db, "budget_fund", fund(other))
    add(db, "reservation", reservation(project))
    rejected(
        db,
        "reservation_fund",
        dict(
            project_id=project,
            reservation_id="reservation",
            fund_id=fund_key(other),
            held_tokens=1,
            spent_tokens=0,
        ),
        "ck_reservation_fund_owner",
    )


def test_reservation_fund_key_is_scoped_to_the_project(db, make_project):
    p, other = make_project("p"), make_project("other")
    add(db, "budget_fund", fund())
    for project in (p, other):
        add(db, "reservation", reservation(project))
    values = dict(
        project_id=p, reservation_id="reservation", fund_id=fund_key(None), held_tokens=1, spent_tokens=0
    )
    add(db, "reservation_fund", values)
    add(db, "reservation_fund", values | {"project_id": other})
    rejected(db, "reservation_fund", values, "pk_reservation_fund")
