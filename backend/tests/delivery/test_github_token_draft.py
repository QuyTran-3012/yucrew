from uuid import uuid4

import pytest

from aegisflow.runtime.sealed_box import BoxError, WorkerBox, seal
from tests.api.conftest import *  # noqa: F403


def test_draft_ciphertext_is_bound_to_project_and_profile(engine, db, tmp_path):
    from aegisflow.delivery.github_token import binding

    box = WorkerBox(engine, tmp_path)
    original = binding("project", "profile", "draft", box.key_id)
    ciphertext = seal(box.public_key, original, ("fake-" + uuid4().hex).encode())
    assert box.open(original, ciphertext)
    with pytest.raises(BoxError):
        box.open(binding("project", "other", "draft", box.key_id), ciphertext)
    with pytest.raises(BoxError):
        box.open(binding("other", "profile", "draft", box.key_id), ciphertext)
    with pytest.raises(BoxError):
        box.open(binding("project", "profile", "draft", box.key_id, "remove"), ciphertext)


def test_create_claim_cancel_and_expire(engine, db, tmp_path, member_project):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from aegisflow.db.tables import github_token_draft
    from aegisflow.delivery import github_token

    project = member_project("github-draft")
    box = WorkerBox(engine, tmp_path)
    now = datetime.now(UTC)
    secret = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        github_token.create(conn, project, "profile", "one", secret, True, True, True, now=now)
        claim = github_token.claim(conn, "one", "worker", now=now)
        assert claim is not None
        assert (
            box.open(
                github_token.binding(project, "profile", "one", box.key_id), claim["ciphertext"]
            ).decode()
            == secret
        )
        assert github_token.claim(conn, "one", "other", now=now) is None
        github_token.cancel(conn, "one", claim["revision"])
        github_token.create(conn, project, "profile", "two", secret, True, False, False, now=now)
        assert github_token.expire(conn, now=now + timedelta(minutes=11)) == 1
        rows = conn.execute(select(github_token_draft).order_by(github_token_draft.c.id)).mappings().all()
        assert [(row["state"], row["ciphertext"], row["key_id"]) for row in rows] == [
            ("cancelled", None, None),
            ("expired", None, None),
        ]


def test_worker_cycle_clears_expired_github_draft(engine, db, tmp_path, member_project):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from aegisflow.db.tables import github_token_draft
    from aegisflow.delivery import github_token
    from aegisflow.runtime.account_cycle import AccountCycle

    project = member_project("github-expiry-cycle")
    cycle = AccountCycle(engine, tmp_path)
    cycle()
    with engine.begin() as conn:
        github_token.create(
            conn,
            project,
            "profile",
            "expired",
            "fake-" + uuid4().hex,
            True,
            True,
            True,
            now=datetime.now(UTC) - timedelta(minutes=11),
        )
    assert cycle()
    with engine.connect() as conn:
        row = (
            conn.execute(select(github_token_draft).where(github_token_draft.c.id == "expired"))
            .mappings()
            .one()
        )
        assert row["state"] == "expired" and row["ciphertext"] is None and row["key_id"] is None
