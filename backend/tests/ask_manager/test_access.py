import pytest
from sqlalchemy import delete

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager.access import resolve, still_allowed
from aegisflow.db import tables as t


def test_scope_and_revocation(engine, owner, member_project, make_project):
    a = member_project("A")
    b = make_project("B")
    with engine.connect() as conn:
        assert resolve(conn, owner, None).project_ids == (a,)
        assert resolve(conn, owner, a).project_ids == (a,)
        for project in (b, "missing", "bad\x00id"):
            with pytest.raises(ApiError) as error:
                resolve(conn, owner, project)
            assert error.value.status == 404
        assert still_allowed(conn, owner, (a,))
        conn.commit()
        with engine.begin() as other:
            other.execute(delete(t.project_member).where(t.project_member.c.project_id == a))
        assert not still_allowed(conn, owner, (a,))
