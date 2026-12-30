from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select

from aegisflow.api.errors import ApiError
from aegisflow.api.paging import encode_cursor, page
from aegisflow.db.tables import event, project, repository_operation


def test_paging_same_values_and_insertion(engine, db):
    with engine.begin() as conn:
        conn.execute(insert(project), [{"id": f"p{i:03}", "name": "same"} for i in range(120)])
        cursor = None
        found = []
        while True:
            rows, cursor = page(
                conn, select(project), project.c.name, project.c.id, cursor=cursor, limit=7, descending=False
            )
            found.extend(row.id for row in rows)
            if len(found) == 7:
                conn.execute(insert(project).values(id="p120", name="same"))
            if cursor is None:
                break
        assert found == [f"p{i:03}" for i in range(121)]


@pytest.mark.parametrize("cursor", ["!", "e30", "", encode_cursor("not-a-date", "a")])
def test_invalid_cursor(engine, db, cursor):
    with engine.connect() as conn, pytest.raises(ApiError) as error:
        page(
            conn,
            select(repository_operation),
            repository_operation.c.started_at,
            repository_operation.c.id,
            cursor=cursor,
            limit=7,
            descending=False,
        )
    assert error.value.code == "invalid_cursor"


def test_paging_identical_created_times_with_new_row(engine, db, member_project, bind_repository):
    project_id = member_project("paging")
    repo_id = bind_repository(project_id)
    stamp = datetime(2026, 1, 1, tzinfo=UTC)

    def row(i):
        return {
            "project_id": project_id,
            "id": f"o{i:03}",
            "repository_id": repo_id,
            "action": "check-access",
            "status": "succeeded",
            "epoch": 1,
            "started_at": stamp,
        }

    with engine.begin() as conn:
        conn.execute(insert(repository_operation), [row(i) for i in range(120)])
        cursor = None
        found = []
        while True:
            rows, cursor = page(
                conn,
                select(repository_operation),
                repository_operation.c.started_at,
                repository_operation.c.id,
                cursor=cursor,
                limit=7,
                descending=False,
            )
            found.extend(item.id for item in rows)
            if len(found) == 7:
                conn.execute(insert(repository_operation).values(**row(120)))
            if cursor is None:
                break
        assert found == [f"o{i:03}" for i in range(121)]


@pytest.mark.parametrize("value,row_id", [("bad\x00value", "a"), ("a", "bad\x00id")])
def test_cursor_rejects_nul(engine, db, value, row_id):
    with engine.connect() as conn, pytest.raises(ApiError) as error:
        page(conn, select(project), project.c.name, project.c.id, cursor=encode_cursor(value, row_id))
    assert error.value.code == "invalid_cursor"


def test_cursor_rejects_naive_datetime(engine, db):
    with engine.connect() as conn, pytest.raises(ApiError) as error:
        page(
            conn,
            select(repository_operation),
            repository_operation.c.started_at,
            repository_operation.c.id,
            cursor=encode_cursor("2026-01-01T00:00:00", "a"),
        )
    assert error.value.code == "invalid_cursor"


@pytest.mark.parametrize("value", [str(2**63), str(-(2**63) - 1)])
def test_cursor_rejects_out_of_range_integer(engine, db, value):
    with engine.connect() as conn, pytest.raises(ApiError) as error:
        page(conn, select(event), event.c.stream_seq, event.c.project_id, cursor=encode_cursor(value, "a"))
    assert error.value.code == "invalid_cursor"
