import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select

from aegisflow.db import tables as t
from aegisflow.knowledge import revoke
from aegisflow.knowledge.catalog import KnowledgeRefused
from aegisflow.knowledge.served import served, still_served
from aegisflow.orchestration import commit
from tests.orchestration.conftest import REGISTRY


def give(engine, case, *drafts):
    with engine.begin() as conn:
        revoke.give(conn, case.lease, [(d.version_id, d.digest) for d in drafts], now=case.at)


def withdraw(engine, kb, project, draft, reason, *, whole=False):
    action = revoke.revoke_source if whole else revoke.revoke_version
    target = draft.source_id if whole else draft.version_id
    with engine.begin() as conn:
        action(conn, project, target, reason=reason, actor_id=kb.owner)


def finish(engine, case):
    """True khi kết quả của lượt được nhận."""
    prepared = commit.prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)
    try:
        with engine.begin() as conn:
            commit.accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
        return True
    except commit.LeaseLost:
        return False


def epoch(engine, project):
    with engine.connect() as conn:
        return conn.scalar(select(t.project.c.knowledge_epoch).where(t.project.c.id == project))


def read(engine, project):
    with engine.connect() as conn:
        return served(conn, project, "python", None)


def reread(engine, project, cached):
    with engine.connect() as conn:
        return still_served(conn, project, cached)


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize(("reason", "accepted"), [("rights", False), ("outdated", True)])
def test_revocation_while_an_attempt_runs(engine, kb, commit_case, reason, accepted, whole):
    case = commit_case()
    draft = kb.live(case.p)
    give(engine, case, draft)
    withdraw(engine, kb, case.p, draft, reason, whole=whole)
    assert epoch(engine, case.p) == (0 if accepted else 1)
    assert finish(engine, case) is accepted


def test_unrelated_attempt_keeps_its_result(engine, kb, commit_case):
    case, other = commit_case(), commit_case()
    draft, kept = kb.live(case.p), kb.live(case.p, "kept")
    give(engine, case, kept)
    withdraw(engine, kb, case.p, draft, "rights")
    assert finish(engine, case) and finish(engine, other)


def test_shared_source_covers_every_project_that_runs_with_it(engine, kb, commit_case):
    first, second, idle = commit_case(), commit_case(), commit_case()
    draft = kb.live(None)
    give(engine, first, draft)
    give(engine, second, draft)
    withdraw(engine, kb, None, draft, "rights", whole=True)
    assert [epoch(engine, case.p) for case in (first, second, idle)] == [1, 1, 0]
    assert [finish(engine, case) for case in (first, second, idle)] == [False, False, True]


def test_outdated_can_still_become_a_rights_revocation(engine, kb, commit_case):
    case = commit_case()
    draft = kb.live(case.p)
    give(engine, case, draft)
    withdraw(engine, kb, case.p, draft, "outdated")
    withdraw(engine, kb, case.p, draft, "rights")
    with pytest.raises(KnowledgeRefused, match="revoked"):
        withdraw(engine, kb, case.p, draft, "outdated")
    with pytest.raises(KnowledgeRefused, match="revoked"):
        withdraw(engine, kb, case.p, draft, "rights")
    assert not finish(engine, case)


def test_outdated_source_can_still_become_a_rights_revocation(engine, kb, commit_case):
    case = commit_case()
    draft = kb.live(case.p)
    give(engine, case, draft)
    withdraw(engine, kb, case.p, draft, "outdated", whole=True)
    withdraw(engine, kb, case.p, draft, "rights", whole=True)
    with pytest.raises(KnowledgeRefused, match="revoked"):
        withdraw(engine, kb, case.p, draft, "rights", whole=True)
    assert not finish(engine, case)


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("reason", ["rights", "outdated"])
@pytest.mark.parametrize("shared", [False, True])
def test_warm_cache_gives_nothing_after_revocation(engine, kb, make_project, reason, whole, shared):
    project = make_project("p")
    scope = None if shared else project
    draft = kb.live(scope)
    cached = read(engine, project)
    assert reread(engine, project, cached) == cached.versions != ()
    withdraw(engine, kb, scope, draft, reason, whole=whole)
    assert reread(engine, project, cached) == ()
    assert read(engine, project).versions == ()


def test_cache_of_an_older_epoch_or_another_project_is_refused(engine, kb, make_project):
    project, other = make_project("p"), make_project("other")
    kb.live(None, "shared")
    draft = kb.live(project)
    cached = read(engine, project)
    assert reread(engine, other, cached) == ()
    withdraw(engine, kb, project, draft, "rights")
    assert reread(engine, project, cached) == ()
    fresh = read(engine, project)
    assert [item.entry.body for item in reread(engine, project, fresh)] == ["shared"]


def test_give_refuses_what_the_attempt_may_not_hold(engine, kb, commit_case, make_project):
    case = commit_case()
    foreign, unapproved = kb.live(make_project("other")), kb.create(case.p, "draft")
    for draft in (foreign, unapproved, foreign.model_copy(update={"version_id": "nope"})):
        with pytest.raises(KnowledgeRefused, match="missing"):
            give(engine, case, draft)
    draft = kb.live(case.p)
    with pytest.raises(KnowledgeRefused, match="stale_digest"):
        give(engine, case, draft.model_copy(update={"digest": "a" * 64}))
    lost = case.lease.model_copy(update={"policy_epoch": 9})
    with pytest.raises(KnowledgeRefused, match="lease_lost"), engine.begin() as conn:
        revoke.give(conn, lost, [(draft.version_id, draft.digest)], now=case.at)
    withdraw(engine, kb, case.p, draft, "outdated")
    with pytest.raises(KnowledgeRefused, match="revoked"):
        give(engine, case, draft)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.knowledge_use)) == 0


def test_revoking_another_projects_source_is_missing(engine, kb, make_project):
    mine, other = make_project("mine"), make_project("other")
    draft, shared = kb.live(other), kb.live(None, "shared")
    for target in (draft, shared, draft.model_copy(update={"version_id": "nope", "source_id": "nope"})):
        for whole in (False, True):
            with pytest.raises(KnowledgeRefused, match="^missing$"):
                withdraw(engine, kb, mine, target, "rights", whole=whole)
    assert {item.entry.body for item in read(engine, other).versions} == {"alpha beta", "shared"}


def race(*actions):
    barrier = threading.Barrier(len(actions), timeout=10)

    def run(action):
        barrier.wait()
        try:
            action()
            return "done"
        except KnowledgeRefused as error:
            return error.code

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(run, actions, timeout=20))


@pytest.mark.parametrize("whole", [False, True])
def test_revoke_and_publish_at_the_same_moment(engine, kb, make_project, whole):
    for number in range(8):
        project = make_project(f"p{number}")
        draft = kb.approve(project, kb.create(project))
        revoked, published = race(
            lambda p=project, d=draft: withdraw(engine, kb, p, d, "rights", whole=whole),
            lambda p=project, d=draft: kb.release(p, d),
        )
        assert revoked == "done" and published in ("done", "revoked")
        assert read(engine, project).versions == ()
        with engine.connect() as conn:
            saved = conn.execute(
                select(t.knowledge_source.c.served_version_id, t.knowledge_version.c.status)
                .join(t.knowledge_version, t.knowledge_version.c.source_id == t.knowledge_source.c.id)
                .where(t.knowledge_source.c.id == draft.source_id)
            ).one()
        assert tuple(saved) == (None, "revoked")


def test_revoke_and_give_at_the_same_moment(engine, kb, commit_case):
    """Hoặc lượt không nhận được bản, hoặc kết quả của nó bị từ chối."""
    for _ in range(6):
        case = commit_case()
        draft = kb.live(case.p)
        given, revoked = race(
            lambda c=case, d=draft: give(engine, c, d),
            lambda c=case, d=draft: withdraw(engine, kb, c.p, d, "rights"),
        )
        assert revoked == "done" and given in ("done", "revoked")
        assert finish(engine, case) is (given == "revoked")


def test_give_waits_for_a_revocation_in_progress(engine, kb, commit_case):
    case = commit_case()
    draft = kb.live(case.p)
    outcome = []

    def late():
        try:
            give(engine, case, draft)
            outcome.append("done")
        except KnowledgeRefused as error:
            outcome.append(error.code)

    thread = threading.Thread(target=late)
    with engine.begin() as conn:
        revoke.revoke_version(conn, case.p, draft.version_id, reason="rights", actor_id=kb.owner)
        thread.start()
        thread.join(0.5)
        assert outcome == []
    thread.join(10)
    assert outcome == ["revoked"]


def test_revoke_and_accept_at_the_same_moment(engine, kb, commit_case):
    for _ in range(6):
        case = commit_case()
        draft = kb.live(case.p)
        give(engine, case, draft)
        results = []
        assert race(
            lambda c=case, r=results: r.append(finish(engine, c)),
            lambda c=case, d=draft: withdraw(engine, kb, c.p, d, "rights"),
        ) == ["done", "done"]
        with engine.connect() as conn:
            raised = conn.scalar(select(t.request.c.policy_epoch).where(t.request.c.id == case.r))
        # Chốt trước thì không còn gì để rút; rút trước thì kết quả bị từ chối.
        assert (results, raised) in (([True], 0), ([False], 1))
