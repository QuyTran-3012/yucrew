from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import delete, event, select, update

from aegisflow.db.tables import external_operation, request
from aegisflow.delivery.draft_pr import (
    BaseMoved,
    DeliveryStopped,
    DeliveryUnknown,
    DraftIntent,
    ensure_draft,
    lookup_operation,
)
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed, PullInfo, RepoInfo
from aegisflow.delivery.transport import Transport, TransportFailed
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.orchestration.recovery import reconcile_operations
from tests.delivery.test_repositories import git


class Death(BaseException):
    pass


class GitHub(GitHubClient):
    def __init__(self, intent, head):
        self.intent, self.head = intent, head
        self.repo_id = intent.github_repo_id
        self.pulls = []
        self.texts = []
        self.creates = 0
        self.before = lambda: None
        self.after = lambda: None
        self.error = None

    def repository(self, remote, *, network_read=False):
        return RepoInfo(
            id=self.repo_id,
            default_branch="main",
            private=True,
            archived=False,
            can_read=True,
            can_push=True,
            can_open_pr=True,
        )

    def pull(self, **over):
        i = self.intent
        return PullInfo(
            number=1,
            url="https://github.com/example/repo/pull/1",
            state="open",
            merged=False,
            draft=True,
            head_sha=self.head(),
            head_ref=i.branch,
            head_repo_id=i.github_repo_id,
            base_ref=i.base_branch,
            base_sha=i.base_sha,
        ).model_copy(update=over)

    def find_pulls(self, remote, head_branch):
        return tuple(self.pulls)

    def get_pull(self, remote, number):
        return next(p for p in self.pulls if p.number == number).model_copy(update={"head_sha": self.head()})

    def update_pull(self, remote, number, *, title, body):
        self.texts.append((title, body))
        return self.get_pull(remote, number)

    def create_draft(self, remote, **kwargs):
        self.before()
        self.creates += 1
        self.pulls.append(self.pull())
        self.texts.append((kwargs["title"], kwargs["body"]))
        self.after()
        if self.error:
            raise GitHubFailed(self.error)
        return self.pulls[-1]


@pytest.fixture
def delivery(engine, db, make_project, make_request, bind_repository, tmp_path):
    project = make_project("delivery")
    repository = bind_repository(project)
    request_id = make_request(project)
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "commit", "--allow-empty", "-qm", "base")
    base = git(source, "rev-parse", "HEAD")
    bare = tmp_path / "remote.git"
    git(tmp_path, "clone", "--bare", str(source), str(bare))
    git(source, "commit", "--allow-empty", "-qm", "head")
    head = git(source, "rev-parse", "HEAD")
    git(bare, "fetch", "--", str(source), head + ":refs/aegisflow/test")
    repo = tmp_path / "clone.git"
    git(tmp_path, "clone", "--bare", str(source), str(repo))
    intent = DraftIntent(
        project_id=project,
        request_id=request_id,
        repository_id=repository,
        github_repo_id=42,
        owner="example",
        name="repo",
        branch="aegisflow/REQ-001",
        base_branch="main",
        base_sha=base,
        head_sha=head,
        title="Delivery",
        body="Criteria and evidence",
    )
    transport = Transport(None, allow_file=True, url_for=lambda _: str(bare))
    calls = []
    original = transport.push

    def push(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    transport.push = push
    github = GitHub(intent, lambda: git(bare, "rev-parse", "refs/heads/" + intent.branch))

    def run(i=intent, allowed=lambda conn: True, sleep=lambda seconds: None):
        return ensure_draft(
            engine, i, repo=repo, transport=transport, github=github, allowed=allowed, sleep=sleep
        )

    return intent, repo, bare, transport, github, calls, run


@pytest.mark.parametrize(
    "point", ["before_push", "after_push", "before_create", "after_create", "last_commit"]
)
def test_death_retries_once(engine, delivery, monkeypatch, point):
    i, _, bare, transport, github, calls, run = delivery
    push = transport.push

    def die():
        raise Death()

    def crash_commit(conn):
        rows = conn.execute(select(external_operation)).all()
        if len(rows) == 2 and all(r.status == "confirmed" for r in rows):
            die()

    if point in ("before_push", "after_push"):

        def crash(*args, **kwargs):
            if point == "before_push":
                die()
            push(*args, **kwargs)
            die()

        monkeypatch.setattr(transport, "push", crash)
    elif point == "last_commit":
        event.listen(engine, "commit", crash_commit)
    else:
        setattr(github, "before" if point == "before_create" else "after", die)
    try:
        with pytest.raises(Death):
            run()
    finally:
        if point == "last_commit":
            event.remove(engine, "commit", crash_commit)
    monkeypatch.setattr(transport, "push", push)
    github.before = github.after = lambda: None
    receipt = run()
    assert run() == receipt
    assert git(bare, "rev-parse", "refs/heads/" + i.branch) == i.head_sha
    assert len(calls) == github.creates == len(github.pulls) == 1
    with engine.connect() as conn:
        rows = conn.execute(select(external_operation)).all()
    assert len(rows) == 2
    assert all(r.status == "confirmed" and r.settled_at is not None for r in rows)


@pytest.mark.parametrize("kind", ["push", "create"])
def test_lost_response(delivery, monkeypatch, kind):
    _, _, _, transport, github, calls, run = delivery
    if kind == "push":
        push = transport.push

        def lost(*args, **kwargs):
            push(*args, **kwargs)
            raise TransportFailed("transport_failed")

        monkeypatch.setattr(transport, "push", lost)
    else:
        github.error = "unknown_outcome"
    assert run().draft
    assert len(calls) == github.creates == 1


@pytest.mark.parametrize(
    "case,code",
    [
        ("foreign", "remote_moved"),
        ("base", "base_moved_before_push"),
        ("two", "pull_ambiguous"),
        ("closed", "pull_closed"),
    ],
)
def test_stop(delivery, case, code):
    i, _, bare, _, github, calls, run = delivery
    if case == "foreign":
        git(bare, "update-ref", "refs/heads/" + i.branch, i.base_sha)
    elif case == "base":
        git(bare, "update-ref", "refs/heads/main", i.head_sha)
    else:
        git(bare, "update-ref", "refs/heads/" + i.branch, i.head_sha)
        github.pulls = (
            [github.pull(state="closed")] if case == "closed" else [github.pull(), github.pull(number=2)]
        )
    with pytest.raises(DeliveryStopped, match=code):
        run()
    assert github.creates == 0
    if case in ("base", "foreign"):
        assert not calls


def test_moved_base_carries_the_fetched_tip(delivery):
    i, repo, bare, _, github, calls, run = delivery
    author = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
    new = git(bare, *author, "commit-tree", i.base_sha + "^{tree}", "-p", i.base_sha, "-m", "Moved")
    git(bare, "update-ref", "refs/heads/main", new)
    with pytest.raises(BaseMoved) as stopped:
        run()
    assert (stopped.value.code, stopped.value.tip) == ("base_moved_before_push", new)
    assert git(repo, "cat-file", "-t", new) == "commit"
    assert not calls and github.creates == 0


@pytest.mark.parametrize("case", ["deleted_base", "foreign_branch", "pushed_before"])
def test_other_stops_are_not_a_moved_base(engine, delivery, case):
    i, _, bare, _, _, calls, run = delivery
    if case == "pushed_before":
        run()
        calls.clear()
    if case == "deleted_base":
        git(bare, "update-ref", "-d", "refs/heads/main")
    else:
        git(bare, "update-ref", "refs/heads/main", i.head_sha)
        git(bare, "update-ref", "refs/heads/" + i.branch, i.base_sha)
    with pytest.raises(DeliveryStopped) as stopped:
        run()
    assert type(stopped.value) is DeliveryStopped and stopped.value.code == "stale_revision"
    assert not calls


def test_fork_backup_and_repair(engine, delivery):
    i, repo, bare, _, github, calls, run = delivery
    git(bare, "update-ref", "refs/heads/" + i.branch, i.head_sha)
    github.pulls = [github.pull(number=99, head_repo_id=99)]
    first = run()
    assert github.creates == 1
    with engine.begin() as conn:
        conn.execute(delete(external_operation))
    assert run() == first
    assert not calls
    new = git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit-tree",
        i.head_sha + "^{tree}",
        "-p",
        i.head_sha,
        "-m",
        "repair",
    )
    github.head = lambda: git(bare, "rev-parse", "refs/heads/" + i.branch)
    receipt = run(i.model_copy(update={"head_sha": new}))
    assert receipt.number == first.number and receipt.head_sha == new
    assert len(calls) == github.creates == 1


def test_lease_lost_between_push_and_pull(delivery):
    _, _, _, _, github, calls, run = delivery
    with pytest.raises(LeaseLost):
        run(allowed=lambda conn: not calls)
    assert len(calls) == 1 and github.creates == 0


def test_two_workers(delivery):
    *_, github, calls, run = delivery
    barrier = Barrier(2)

    def worker():
        barrier.wait(timeout=10)
        try:
            return run()
        except DeliveryUnknown as error:
            assert error.code == "repository_busy"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=30) for f in [pool.submit(worker), pool.submit(worker)]]
    assert any(results)
    assert len(calls) == github.creates == 1


def test_no_row_lock_during_calls(engine, delivery):
    i, _, _, transport, github, _, run = delivery

    def change():
        with engine.begin() as conn:
            rows = conn.execute(select(external_operation)).all()
            assert any(
                r.kind == ("pull_request" if github.creates == 0 and len(rows) == 2 else "push")
                and r.status == "intended"
                for r in rows
            )
            assert all(
                set(("repository_id", "branch", "expected", "base_branch")) <= r.receipt.keys() for r in rows
            )
            conn.exec_driver_sql("SET LOCAL lock_timeout = '1s'")
            conn.execute(
                update(request).where(request.c.id == i.request_id).values(revision=request.c.revision + 1)
            )

    push = transport.push

    def checked(*args, **kwargs):
        change()
        return push(*args, **kwargs)

    transport.push = checked
    github.before = change
    assert run().draft
    with engine.connect() as conn:
        assert conn.scalar(select(request.c.revision)) == 3


@pytest.mark.parametrize("state", ["confirmed", "failed", "unknown"])
def test_reconcile_operations(engine, delivery, state):
    i, repo, bare, transport, github, calls, run = delivery
    run()
    if state == "failed":
        git(bare, "update-ref", "-d", "refs/heads/" + i.branch)
        github.pulls.clear()
    elif state == "unknown":
        git(bare, "update-ref", "refs/heads/" + i.branch, i.base_sha)
        github.pulls = [github.pull(state="closed")]
    with engine.begin() as conn:
        conn.execute(update(external_operation).values(status="unknown", settled_at=None))
        conn.execute(update(request).values(status="blocked", blocked_reason="reconciliation_required"))

    def lookup(row):
        return lookup_operation(
            row, repo_for=lambda _: repo, transport_for=lambda _: transport, github_for=lambda _: github
        )

    assert reconcile_operations(engine, lookup) == (0 if state == "unknown" else 2)
    with engine.connect() as conn:
        assert {r.status for r in conn.execute(select(external_operation))} == {state}
        assert conn.scalar(select(request.c.blocked_reason)) == (
            "reconciliation_required" if state == "unknown" else "crash"
        )
    assert len(calls) == github.creates == 1


def test_busy_and_lease_write_nothing(engine, delivery):
    from aegisflow.delivery.locks import repository_lock

    i, _, _, transport, github, calls, run = delivery

    def forbidden(*args):
        pytest.fail("outside_call_after_lease_lost")

    transport.ls_remote = github.find_pulls = forbidden
    with repository_lock(engine, i.repository_id) as acquired:
        assert acquired
        with pytest.raises(DeliveryUnknown, match="repository_busy"):
            run()
    with pytest.raises(LeaseLost):
        run(allowed=lambda conn: False)
    with engine.connect() as conn:
        assert conn.execute(select(external_operation)).all() == []
    assert not calls and github.creates == 0


@pytest.mark.parametrize(
    "code", ["transport_failed", "push_refused", "auth_failed", "not_found", "remote_moved"]
)
def test_push_failure_retries_failed_intent(engine, delivery, monkeypatch, code):
    _, _, _, transport, _, _, run = delivery
    original = transport.push

    def fail(*args):
        raise TransportFailed(code)

    monkeypatch.setattr(transport, "push", fail)
    with pytest.raises(DeliveryUnknown if code == "transport_failed" else DeliveryStopped, match=code):
        run()
    with engine.connect() as conn:
        row = conn.execute(select(external_operation)).one()
    assert row.status == ("unknown" if code == "transport_failed" else "failed")
    monkeypatch.setattr(transport, "push", original)
    assert run().draft


@pytest.mark.parametrize("code", ["rate_limited", "unknown_outcome"])
def test_temporary_create_stays_unknown(engine, delivery, code):
    _, _, _, _, github, _, run = delivery

    def fail():
        raise GitHubFailed(code)

    github.before = fail
    with pytest.raises(DeliveryUnknown, match=code):
        run()
    with engine.connect() as conn:
        assert (
            conn.execute(
                select(external_operation.c.status).where(external_operation.c.kind == "pull_request")
            ).scalar_one()
            == "unknown"
        )
    github.before = lambda: None
    assert run().draft and github.creates == 1


def test_poll_old_head_and_confirmed_receipt_immutable(engine, delivery):
    i, _, bare, _, github, _, run = delivery
    git(bare, "update-ref", "refs/heads/" + i.branch, i.head_sha)
    github.pulls = [github.pull(head_sha=i.base_sha)]
    observed = []

    def old(remote, number):
        observed.append(number)
        return github.pulls[0]

    github.get_pull = old
    waits = []
    with pytest.raises(DeliveryUnknown):
        run(sleep=waits.append)
    assert observed == [1, 1, 1] and waits == [2, 2]
    github.pulls = [github.pull()]
    run()
    with engine.connect() as conn:
        before = conn.execute(select(external_operation).order_by(external_operation.c.kind)).all()
    github.pulls = [github.pull(number=2)]
    with pytest.raises(DeliveryUnknown):
        run()
    with engine.connect() as conn:
        assert conn.execute(select(external_operation).order_by(external_operation.c.kind)).all() == before


def test_token_never_in_rows_or_logs(engine, delivery, caplog):
    _, _, _, transport, _, _, run = delivery
    token = "gh" + "s_" + "z" * 30

    def fail(*args):
        raise TransportFailed(token)

    transport.push = fail
    with pytest.raises(DeliveryUnknown) as error:
        run()
    assert bool(error.value.code == "unknown_outcome")
    with engine.connect() as conn:
        rows = conn.execute(select(external_operation)).all()
    assert all(token not in str(row) for row in rows)
    assert token not in caplog.text


def test_create_lost_response_ambiguous_is_unknown(engine, delivery):
    _, _, _, _, github, _, run = delivery

    def ambiguous():
        github.pulls.append(github.pull(number=2))

    github.after, github.error = ambiguous, "unknown_outcome"
    with pytest.raises(DeliveryUnknown):
        run()
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(external_operation.c.status).where(external_operation.c.kind == "pull_request")
            )
            == "unknown"
        )


def test_push_outcome_unreadable(engine, delivery):
    _, _, _, transport, _, _, run = delivery
    read = transport.ls_remote
    pushed = False

    def push(*args):
        nonlocal pushed
        pushed = True
        raise TransportFailed("transport_failed")

    def ls(*args):
        if pushed:
            raise TransportFailed("transport_failed")
        return read(*args)

    transport.push, transport.ls_remote = push, ls
    with pytest.raises(DeliveryUnknown):
        run()
    with engine.connect() as conn:
        assert conn.scalar(select(external_operation.c.status)) == "unknown"


def test_lookup_expected_head_and_stale_pull_is_read_only(engine, delivery):
    i, repo, _, transport, github, calls, run = delivery
    run()
    with engine.begin() as conn:
        push = conn.execute(select(external_operation).where(external_operation.c.kind == "push")).one()
        conn.execute(
            update(external_operation).values(head_sha=i.base_sha, status="unknown", settled_at=None)
        )
        conn.execute(
            update(external_operation)
            .where(external_operation.c.kind == "push")
            .values(receipt=push.receipt | {"expected": i.head_sha})
        )
    with engine.connect() as conn:
        before = conn.execute(select(external_operation).order_by(external_operation.c.kind)).all()
    results = [
        lookup_operation(
            r, repo_for=lambda _: repo, transport_for=lambda _: transport, github_for=lambda _: github
        )[0]
        for r in before
    ]
    assert results == ["unknown", "failed"]
    with engine.connect() as conn:
        assert conn.execute(select(external_operation).order_by(external_operation.c.kind)).all() == before
    assert len(calls) == github.creates == 1


def test_repository_replacement_stops_before_push(delivery):
    _, _, _, _, github, calls, run = delivery
    github.repo_id += 1
    with pytest.raises(DeliveryStopped, match="not_found"):
        run()
    assert not calls and github.creates == 0


def test_after_the_push_neither_a_moved_base_nor_a_ready_pull_request_stops_a_retry(delivery):
    i, _, bare, _, github, calls, run = delivery
    first = run()
    assert first.base_sha == i.base_sha
    git(bare, "update-ref", "refs/heads/main", i.head_sha)
    github.pulls = [github.pull(draft=False, base_sha=i.head_sha)]
    again = run()
    assert (again.number, again.head_sha, again.base_sha) == (first.number, i.head_sha, i.base_sha)
    assert len(calls) == github.creates == 1


def test_adopt_updates_text_before_confirmation_and_retries_failure(engine, delivery):
    i, _, bare, _, github, _, run = delivery
    git(bare, "update-ref", "refs/heads/" + i.branch, i.head_sha)
    github.pulls = [github.pull()]
    calls = []

    def update_pull(remote, number, *, title, body):
        calls.append((number, title, body))
        if len(calls) == 1:
            raise GitHubFailed("unknown_outcome")
        return github.pull()

    github.update_pull = update_pull
    with pytest.raises(DeliveryUnknown):
        run()
    with engine.connect() as conn:
        row = conn.execute(
            select(external_operation).where(external_operation.c.kind == "pull_request")
        ).one()
        assert row.status != "confirmed"
    run()
    run()
    assert calls == [(1, i.title, i.body), (1, i.title, i.body)]
