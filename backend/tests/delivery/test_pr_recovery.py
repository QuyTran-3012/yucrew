import shutil
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, insert, select, update

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.github_api import GitHubFailed
from aegisflow.delivery.locks import repository_lock
from tests.delivery.test_draft_pr import Death
from tests.delivery.test_draft_pr import delivery as draft_delivery  # noqa: F401
from tests.delivery.test_pr_stage import pr_case  # noqa: F401
from tests.delivery.test_repositories import git


@pytest.mark.parametrize(
    "code,expected", [("auth_failed", ErrorKind.AUTH), ("rate_limited", ErrorKind.TIMEOUT)]
)
def test_github_failure_through_stage(pr_case, monkeypatch, code, expected):  # noqa: F811
    _, _, transport, github, pushes, _, run, _, _ = pr_case
    github_calls, remote_calls = [], []

    def fail(*args):
        github_calls.append(1)
        raise GitHubFailed(code)

    monkeypatch.setattr(github, "repository", fail)
    monkeypatch.setattr(transport, "ls_remote", lambda *a, **k: remote_calls.append(1))
    assert run().error_kind == expected
    assert len(github_calls) == 1 and len(remote_calls) == len(pushes) == github.creates == 0


def test_locked_repository_times_out(pr_case, engine, monkeypatch):  # noqa: F811
    intent, _, transport, github, pushes, _, run, _, _ = pr_case
    github_calls, remote_calls = [], []
    monkeypatch.setattr(github, "repository", lambda *a: github_calls.append(1))
    monkeypatch.setattr(transport, "ls_remote", lambda *a, **k: remote_calls.append(1))
    with repository_lock(engine, intent.repository_id) as acquired:
        assert acquired
        assert run().error_kind == ErrorKind.TIMEOUT
    assert len(github_calls) == len(remote_calls) == len(pushes) == github.creates == 0


def test_closed_pull_requires_reconciliation(pr_case, draft_delivery, monkeypatch):  # noqa: F811
    intent, _, transport, github, pushes, _, run, _, _ = pr_case
    bare = draft_delivery[2]
    git(bare, "update-ref", "refs/heads/" + intent.branch, intent.head_sha)
    github.pulls = [github.pull(state="closed")]
    github_calls, remote_calls = [], []
    repository, ls_remote, find_pulls = github.repository, transport.ls_remote, github.find_pulls
    monkeypatch.setattr(github, "find_pulls", lambda *a: (github_calls.append(1), find_pulls(*a))[1])
    monkeypatch.setattr(github, "repository", lambda *a: (github_calls.append(1), repository(*a))[1])
    monkeypatch.setattr(
        transport, "ls_remote", lambda *a, **k: (remote_calls.append(1), ls_remote(*a, **k))[1]
    )
    assert run().error_kind == ErrorKind.RECONCILIATION_REQUIRED
    assert len(github_calls) == 2 and len(remote_calls) == 1
    assert len(pushes) == github.creates == 0


def test_death_after_push_is_reconciled_once(pr_case, engine, tmp_path, monkeypatch):  # noqa: F811
    from aegisflow.delivery import repositories
    from aegisflow.orchestration.recovery import reconcile_operations

    intent, clone, transport, github, pushes, stage, run, _, _ = pr_case
    target = tmp_path / "clones" / intent.repository_id
    target.parent.mkdir()
    shutil.copytree(clone, target)
    original_push = transport.push
    github_calls, remote_calls = [], []
    repository, ls_remote, find_pulls = github.repository, transport.ls_remote, github.find_pulls
    monkeypatch.setattr(github, "find_pulls", lambda *a: (github_calls.append(1), find_pulls(*a))[1])
    monkeypatch.setattr(github, "repository", lambda *a: (github_calls.append(1), repository(*a))[1])
    monkeypatch.setattr(
        transport, "ls_remote", lambda *a, **k: (remote_calls.append(1), ls_remote(*a, **k))[1]
    )

    def die(*args, **kwargs):
        original_push(*args, **kwargs)
        raise Death()

    monkeypatch.setattr(transport, "push", die)
    with pytest.raises(Death):
        run()
    with engine.connect() as conn:
        before = conn.execute(select(t.external_operation)).one()
    assert before.status == "intended" and len(pushes) == 1 and github.creates == 0
    monkeypatch.setattr(repositories, "Transport", lambda token: transport)
    monkeypatch.setattr(repositories, "GitHubClient", lambda token: github)
    seen = []

    def lookup(op):
        seen.append(op.id)
        return repositories.reconciliation_lookup(engine, data_dir=tmp_path, operation=op)

    assert reconcile_operations(engine, lookup) == 0
    assert seen == []
    with engine.connect() as conn:
        assert conn.execute(select(t.external_operation)).one() == before
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == "pr-attempt")
            .values(ended_at=datetime.now(UTC), holds_write=False)
        )
    assert reconcile_operations(engine, lookup) == 1
    assert len(seen) == 1
    monkeypatch.setattr(transport, "push", original_push)
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=intent.project_id,
                request_id=intent.request_id,
                stage_run_id="pr-run",
                id="retry-attempt",
                generation=2,
                policy_epoch=0,
                holds_write=True,
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    retry = stage.model_copy(update={"attempt_id": "retry-attempt", "generation": 2})
    assert run(retry).error_kind is None
    assert len(pushes) == github.creates == len(github.pulls) == 1
    assert len(github_calls) == 3 and github.creates == 1 and len(remote_calls) == 4


def test_recovery_waits_for_attempt_before_inspecting_unpushed_intent(pr_case, engine, tmp_path, monkeypatch):  # noqa: F811
    from aegisflow.delivery import repositories
    from aegisflow.orchestration.recovery import reconcile_operations

    intent, clone, transport, github, pushes, _, run, _, _ = pr_case
    target = tmp_path / "clones" / intent.repository_id
    target.parent.mkdir()
    shutil.copytree(clone, target)
    remote_calls, github_calls = [], []
    original, repository = transport.ls_remote, github.repository
    monkeypatch.setattr(
        transport, "ls_remote", lambda *a, **k: (remote_calls.append(1), original(*a, **k))[1]
    )
    monkeypatch.setattr(github, "repository", lambda *a: (github_calls.append(1), repository(*a))[1])
    monkeypatch.setattr(transport, "push", lambda *a, **k: (_ for _ in ()).throw(Death()))
    with pytest.raises(Death):
        run()
    with engine.connect() as conn:
        before = conn.execute(select(t.external_operation)).one()
    assert before.status == "intended"
    monkeypatch.setattr(repositories, "Transport", lambda token: transport)
    monkeypatch.setattr(repositories, "GitHubClient", lambda token: github)
    seen = []

    def lookup(op):
        seen.append(op.id)
        return repositories.reconciliation_lookup(engine, data_dir=tmp_path, operation=op)

    assert reconcile_operations(engine, lookup) == 0
    with engine.connect() as conn:
        assert conn.execute(select(t.external_operation)).one() == before
    assert not seen and len(remote_calls) == len(github_calls) == 1 and not pushes and github.creates == 0
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == "pr-attempt")
            .values(ended_at=datetime.now(UTC), holds_write=False)
        )
    assert reconcile_operations(engine, lookup) == 1
    with engine.connect() as conn:
        assert conn.execute(select(t.external_operation.c.status)).scalar_one() == "failed"
    assert len(seen) == 1 and len(remote_calls) == 2 and len(github_calls) == 1
    assert not pushes and github.creates == 0


def test_delivery_rows_and_logs_do_not_contain_sensitive_text(pr_case, engine, monkeypatch, caplog):  # noqa: F811
    import logging

    caplog.set_level(logging.DEBUG)
    intent, _, _, github, pushes, _, run, _, _ = pr_case
    description = "private" + " request description sentinel"
    token = "ghs_" + "x" * 30
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id == intent.request_id).values(description=description)
        )
    bodies = []
    create = github.create_draft

    def capture(*args, **kwargs):
        bodies.append(kwargs["body"])
        return create(*args, **kwargs)

    monkeypatch.setattr(github, "create_draft", capture)
    assert run().error_kind is None
    assert len(pushes) == github.creates == len(bodies) == 1 and bodies[0]
    with engine.connect() as conn:
        data = " ".join(
            str(row._mapping)
            for table in (t.external_operation, t.attempt, t.event)
            for row in conn.execute(select(table))
        )
    assert all(value not in data and value not in caplog.text for value in (token, description, bodies[0]))


@pytest.mark.parametrize("case", ["missing", "invalid"])
def test_invalid_security_artifact_does_not_call_remote(pr_case, engine, monkeypatch, case):  # noqa: F811
    _, _, transport, github, pushes, _, run, _, _ = pr_case
    remote_calls, github_calls = [], []
    monkeypatch.setattr(transport, "ls_remote", lambda *a, **k: remote_calls.append(1))
    monkeypatch.setattr(github, "repository", lambda *a: github_calls.append(1))
    with engine.begin() as conn:
        if case == "missing":
            conn.execute(delete(t.artifact).where(t.artifact.c.id == "security"))
        else:
            conn.execute(update(t.artifact).where(t.artifact.c.id == "security").values(content={}))
    assert run().error_kind == ErrorKind.ARTIFACT_INVALID
    assert len(remote_calls) == len(github_calls) == len(pushes) == github.creates == 0
