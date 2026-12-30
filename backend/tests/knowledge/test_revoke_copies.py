"""Thu hồi vì quyền kéo theo mọi bản dùng chung đã chép từ nội dung đó."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select, text

from aegisflow.db import tables as t
from aegisflow.knowledge import publish, revoke
from aegisflow.knowledge.catalog import KnowledgeRefused
from tests.knowledge.test_revoke import epoch, finish, give, read, withdraw


def copy_of(engine, kb, project, draft, *, revision=4):
    with engine.begin() as conn:
        return publish.share(
            conn, project, draft.version_id, digest=draft.digest, revision=revision, actor_id=kb.owner
        )


def release_copy(engine, kb, draft):
    return kb.release(None, kb.approve(None, draft))


def status(engine, draft):
    with engine.connect() as conn:
        return conn.scalar(
            select(t.knowledge_version.c.status).where(t.knowledge_version.c.id == draft.version_id)
        )


def reason_of(engine, draft):
    source = t.knowledge_source.c
    with engine.connect() as conn:
        return conn.scalar(select(source.revoked_reason).where(source.id == draft.source_id))


@pytest.mark.parametrize("whole", [False, True])
def test_rights_revocation_covers_copies_of_copies_and_their_attempts(engine, kb, commit_case, whole):
    case, elsewhere = commit_case(), commit_case()
    origin = kb.live(case.p)
    copy = release_copy(engine, kb, copy_of(engine, kb, case.p, origin))
    second = release_copy(engine, kb, copy_of(engine, kb, None, copy))
    give(engine, elsewhere, second)
    withdraw(engine, kb, case.p, origin, "rights", whole=whole)
    assert [status(engine, d) for d in (origin, copy, second)] == ["revoked"] * 3
    assert [reason_of(engine, d) for d in (copy, second)] == ["rights"] * 2
    assert read(engine, elsewhere.p).versions == ()
    assert epoch(engine, elsewhere.p) == 1
    assert finish(engine, elsewhere) is False


def test_source_revocation_covers_copies_of_every_version(engine, kb, make_project):
    project = make_project("p")
    first = kb.live(project)
    later = kb.approve(project, kb.add(project, first.source_id, "newer"))
    copy = copy_of(engine, kb, project, later, revision=3)
    withdraw(engine, kb, project, first, "rights", whole=True)
    assert status(engine, copy) == "revoked"


def test_revoking_one_version_leaves_the_copy_of_another(engine, kb, make_project):
    project = make_project("p")
    first = kb.live(project)
    later = kb.approve(project, kb.add(project, first.source_id, "newer"))
    copy = copy_of(engine, kb, project, later, revision=3)
    withdraw(engine, kb, project, first, "rights")
    assert status(engine, copy) == "draft"


@pytest.mark.parametrize("whole", [False, True])
def test_outdated_leaves_copies_alone_until_rights(engine, kb, make_project, whole):
    project = make_project("p")
    origin = kb.live(project)
    copy = release_copy(engine, kb, copy_of(engine, kb, project, origin))
    withdraw(engine, kb, project, origin, "outdated", whole=whole)
    assert status(engine, copy) == "published"
    withdraw(engine, kb, project, origin, "rights", whole=whole)
    assert status(engine, copy) == "revoked"


def wait_until_blocked(engine):
    query = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            if conn.scalar(query):
                return
        time.sleep(0.02)
    raise AssertionError("the second transaction never waited for the first")


@pytest.mark.parametrize("first", ["share", "revoke"])
def test_a_copy_made_at_the_same_moment_does_not_escape(engine, kb, make_project, first):
    project = make_project("p")
    origin = kb.live(project)
    holding = threading.Barrier(2, timeout=20)
    made = []

    def share(conn):
        made.append(
            publish.share(
                conn, project, origin.version_id, digest=origin.digest, revision=4, actor_id=kb.owner
            )
        )

    def rights(conn):
        revoke.revoke_version(conn, project, origin.version_id, reason="rights", actor_id=kb.owner)

    leader, follower = (share, rights) if first == "share" else (rights, share)

    def lead():
        with engine.begin() as conn:
            leader(conn)
            holding.wait()
            wait_until_blocked(engine)

    def follow():
        holding.wait()
        with engine.begin() as conn:
            follower(conn)

    with ThreadPoolExecutor(2) as pool:
        running = pool.submit(lead), pool.submit(follow)
        running[0].result(timeout=30)
        if first == "share":
            running[1].result(timeout=30)
            assert status(engine, made[0]) == "revoked"
        else:
            with pytest.raises(KnowledgeRefused, match="revoked"):
                running[1].result(timeout=30)
            assert made == []


def test_cascade_and_give_do_not_deadlock(engine, kb, commit_case):
    # Id nguồn ngẫu nhiên nên nhiều vòng gặp cả hai thứ tự giữa bản gốc và bản chép.
    for _ in range(8):
        case = commit_case()
        origin = kb.live(case.p)
        copy = release_copy(engine, kb, copy_of(engine, kb, case.p, origin))
        start = threading.Barrier(2, timeout=20)

        def use(case=case, drafts=(origin, copy), start=start):
            start.wait()
            try:
                give(engine, case, *drafts)
            except KnowledgeRefused as refusal:
                return refusal.code

        def pull(case=case, origin=origin, start=start):
            start.wait()
            withdraw(engine, kb, case.p, origin, "rights")

        with ThreadPoolExecutor(2) as pool:
            running = pool.submit(use), pool.submit(pull)
            assert running[0].result(timeout=30) in (None, "revoked")
            running[1].result(timeout=30)
        assert status(engine, copy) == "revoked"
