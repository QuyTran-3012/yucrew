from datetime import UTC, datetime
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from aegisflow.ops import store


def test_only_one_certification_command_can_be_claimed():
    now = datetime(2027, 1, 1, tzinfo=UTC)
    db = MagicMock()
    db.execute.return_value.mappings.return_value.first.return_value = {
        "id": "check-waiting",
        "service": None,
        "action": "check",
        "mode": None,
        "wait_ended_at": None,
        "asked_at": now,
    }

    selected = store.take_oldest(db, now, 0)
    query = db.execute.call_args_list[0].args[0]
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    assert selected["id"] == "check-waiting"
    assert "EXISTS" in sql and "certify" in sql and "running" in sql
