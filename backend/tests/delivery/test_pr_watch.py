from types import SimpleNamespace
from typing import Any

from aegisflow.delivery.github_api import PullInfo, RepoInfo
from aegisflow.delivery.pr_watch import observe
from aegisflow.delivery.protection import Protection
from tests.delivery.test_transport import Lab, run_git


def test_observe_checks_and_repository_replacement(tmp_path):
    sha = "a" * 40

    class Github:
        def repository(self, remote):
            return RepoInfo(
                id=1,
                default_branch="main",
                private=True,
                archived=False,
                can_read=True,
                can_push=True,
                can_open_pr=True,
            )

        def get_pull(self, remote, number):
            return PullInfo(
                number=1,
                url="https://github.com/a/b/pull/1",
                state="open",
                merged=False,
                draft=True,
                head_sha=sha,
                head_ref="work",
                head_repo_id=1,
                base_ref="main",
                base_sha=sha,
            )

        def protection(self, remote, branch):
            return Protection(
                required=("ci",), strict=True, bypassable=False, merge_queue=False, readable=True
            )

        def check_states(self, remote, head):
            return {"ci": "success"}

    class Transport:
        def ls_remote(self, clone, remote, refs):
            return {refs[0]: sha}

    receipt = {"owner": "a", "name": "b", "number": 1, "base_branch": "main", "github_repo_id": 1}
    operation = SimpleNamespace(receipt=receipt)
    github: Any = Github()
    transport: Any = Transport()
    result = observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha)
    assert all(result.checks.values())
    assert result.reasons == ()
    github.check_states = lambda *_: {"ci": "failure"}
    assert not observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha).checks[
        "required_suites"
    ]
    github.check_states = lambda *_: {"ci": "success"}
    original_pull = github.get_pull
    github.get_pull = lambda *args: original_pull(*args).model_copy(update={"head_sha": "b" * 40})
    assert not observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha).checks[
        "match_head_commit"
    ]
    github.get_pull = original_pull
    github.protection = lambda *_: Protection(
        required=("ci",), strict=True, bypassable=True, merge_queue=False, readable=True
    )
    assert not observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha).checks[
        "protected_branch"
    ]
    transport.ls_remote = lambda clone, remote, refs: {refs[0]: "b" * 40}
    moved = observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha)
    assert not moved.checks["branch_up_to_date"] and "base_moved" in moved.reasons
    receipt["github_repo_id"] = 2
    result = observe(github, transport, tmp_path, operation=operation, head_sha=sha, base_sha=sha)
    assert not any(result.checks.values())
    assert "repository_changed" in result.reasons
    # Repo khác trùng tên: không được hiểu nhầm là PR đã đóng.
    assert (result.pull_state, result.base_tip) == ("unknown", None)


def test_base_tip_comes_from_the_remote(tmp_path):
    from aegisflow.delivery.transport import Transport

    lab = Lab(tmp_path)
    old = lab.commit(lab.target, "old")
    run_git(lab.target, "update-ref", "refs/heads/main", old)
    receipt = {"owner": "a", "name": "b", "number": 1, "base_branch": "main", "github_repo_id": 1}
    pull = PullInfo(
        number=1,
        url="https://github.com/a/b/pull/1",
        state="open",
        merged=False,
        draft=True,
        head_sha="c" * 40,
        head_ref="work",
        head_repo_id=1,
        base_ref="main",
        base_sha=old,
    )
    github: Any = SimpleNamespace(
        repository=lambda _: SimpleNamespace(id=1),
        get_pull=lambda *_: pull,
        protection=lambda *_: Protection(
            required=("ci",), strict=True, bypassable=False, merge_queue=False, readable=True
        ),
        check_states=lambda *_: {"ci": "success"},
    )
    transport = Transport(None, allow_file=True, url_for=lambda _: str(lab.target))
    operation = SimpleNamespace(receipt=receipt)

    def look():
        return observe(github, transport, lab.clone, operation=operation, head_sha="c" * 40, base_sha=old)

    assert look().checks["branch_up_to_date"]
    new = lab.commit(lab.target, "new", old)
    run_git(lab.target, "update-ref", "refs/heads/main", new)
    moved = look()
    assert not moved.checks["branch_up_to_date"]
    assert moved.base_tip == new and "base_moved" in moved.reasons


def test_record_changes_and_rejects_stale_head(engine, db, tmp_path):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select, update

    from aegisflow.api.decisions import approval_blockers
    from aegisflow.db import tables
    from aegisflow.delivery.pr_watch import Observation, record_observation
    from aegisflow.settings import Settings
    from tests.api.test_schema import _add

    sha = "a" * 40
    at = datetime.now(UTC)
    with engine.begin() as conn:
        _add(conn, tables.project, id="watch-p", name="p")
        _add(conn, tables.stream_counter, project_id="watch-p")
        _add(
            conn,
            tables.request,
            project_id="watch-p",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
            head_sha=sha,
        )

    def record(value, when):
        observation = Observation(
            checks={
                code: value
                for code in ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch")
            },
            reasons=() if value else ("base_moved",),
            pull_state="open",
            base_tip=sha,
        )
        with engine.begin() as conn:
            return record_observation(
                conn, project_id="watch-p", request_id="r", head_sha=sha, observation=observation, at=when
            )

    def blocked():
        gate: Any = SimpleNamespace(kind="pr", blockers=[], digest=None)
        with engine.connect() as conn:
            request = conn.execute(select(tables.request).where(tables.request.c.id == "r")).one()
            return "merge_protection_required" in approval_blockers(
                conn, request, gate, Settings(database_url="test", data_dir=tmp_path)
            )

    assert blocked()
    assert record(True, at)
    assert not blocked()
    assert not record(True, at + timedelta(seconds=1))
    assert record(False, at + timedelta(seconds=2))
    assert blocked()
    assert record(True, at + timedelta(seconds=3))
    assert not blocked()
    with engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(tables.pr_check)) == 12
        assert (
            conn.scalar(
                select(func.count())
                .select_from(tables.event)
                .where(tables.event.c.type == "delivery.checks_changed")
            )
            == 3
        )
        conn.execute(update(tables.request).where(tables.request.c.id == "r").values(head_sha="b" * 40))
    assert not record(False, at + timedelta(seconds=4))


def test_two_workers_record_once(engine, db):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime
    from threading import Barrier

    from sqlalchemy import func, select

    from aegisflow.db import tables
    from aegisflow.delivery.pr_watch import Observation, record_observation
    from tests.api.test_schema import _add

    sha = "b" * 40
    with engine.begin() as conn:
        _add(conn, tables.project, id="race-watch", name="p")
        _add(conn, tables.stream_counter, project_id="race-watch")
        _add(
            conn,
            tables.request,
            project_id="race-watch",
            id="r",
            key="r",
            title="t",
            workflow="feature",
            status="pr_open",
            head_sha=sha,
        )
    observation = Observation(
        checks={
            code: True
            for code in ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch")
        },
        reasons=(),
        pull_state="open",
        base_tip=sha,
    )
    barrier = Barrier(2, timeout=10)

    def record():
        with engine.begin() as conn:
            barrier.wait()
            return record_observation(
                conn,
                project_id="race-watch",
                request_id="r",
                head_sha=sha,
                observation=observation,
                at=datetime.now(UTC),
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: record(), range(2)))
    assert sorted(results) == [False, True]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(tables.pr_check)) == 4
        assert (
            conn.scalar(
                select(func.count())
                .select_from(tables.event)
                .where(tables.event.c.type == "delivery.checks_changed")
            )
            == 1
        )
