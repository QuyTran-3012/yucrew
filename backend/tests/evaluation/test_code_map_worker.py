import os

from sqlalchemy import select, text

from aegisflow.db import tables as t
from aegisflow.evaluation.code_map_worker import scratch_database


def test_each_run_has_fresh_schema_inside_test_database():
    url = os.environ["YUCREW_TEST_DATABASE_URL"]
    with scratch_database(url) as first:
        with first.begin() as conn:
            assert conn.scalar(text("select current_database()")) == "aegisflow_test"
            schema = conn.scalar(text("select current_schema()"))
            assert schema.startswith("measurement_")
            conn.execute(t.project.insert().values(id="measurement", name="measurement"))
    with scratch_database(url) as second:
        with second.connect() as conn:
            assert conn.scalar(text("select current_schema()")) != schema
            assert conn.scalar(select(t.project.c.id)) is None


def test_map_arm_cannot_build_cli_without_map_in_prompt():
    from contextlib import nullcontext
    from types import SimpleNamespace

    import pytest

    from aegisflow.evaluation.code_map_worker import guard_builder

    calls = []
    parts = []
    conn = SimpleNamespace(scalar=lambda _: parts)
    engine = SimpleNamespace(connect=lambda: nullcontext(conn))

    def build(**kw):
        calls.append(kw)

    missing = []
    guarded = guard_builder(engine, "measurement", "on", build, missing)
    with pytest.raises(ValueError, match="measurement_map_prompt_missing"):
        guarded()
    assert not calls
    assert missing == [True]
    parts.append({"kind": "code_map", "tokens": 12})
    guarded()
    assert calls == [{}]
    guard_builder(engine, "measurement", "off", build)()
    assert calls == [{}, {}]
