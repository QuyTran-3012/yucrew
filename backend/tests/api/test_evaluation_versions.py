import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from tests.evaluation import support as s

URL = "/api/v1/evaluations/version"
FIRST, SECOND = s.subject("a"), s.subject("b")


@pytest.fixture
def root(tmp_path, app, engine):
    root = s.corpus(tmp_path)
    s.use(app, root, FIRST)
    s.enable_cli(engine)
    return root


@pytest.fixture
def released(root, engine):
    s.import_release(engine, root)
    return root


def send(client, headers, action, who, *, key=None, reason="ready", revision=None, etag=None):
    current = client.get(URL)
    revision = current.json()["revision"] if revision is None else revision
    return client.post(
        f"{URL}/{action}",
        json={"subjectVersion": who.version, "reason": reason, "revision": revision},
        headers=headers
        | {
            "Idempotency-Key": key or f"{action}-{revision}",
            "If-Match": etag or etag_of("evaluation-version:global", revision),
        },
    )


def test_old_pointer_commands_are_absent_and_leave_state_unchanged(client, signed_in, engine, released):
    before = client.get(URL)
    with engine.connect() as conn:
        rows_before = conn.execute(select(t.evaluation_version)).all()
    for action in ("activate", "rollback"):
        answer = send(client, signed_in, action, FIRST, revision=before.json()["revision"])
        assert answer.status_code == 404
    after = client.get(URL)
    assert after.json() == before.json()
    assert after.headers["etag"] == before.headers["etag"]
    with engine.connect() as conn:
        assert conn.execute(select(t.evaluation_version)).all() == rows_before
