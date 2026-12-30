import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Thread

import httpx
import pytest
from sqlalchemy import insert, select, update

from aegisflow.db.tables import outbox, repository_binding, repository_operation, repository_profile
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.repositories import run_repository_operation
from aegisflow.delivery.transport import Transport


def test_credential_ref_is_scoped_to_project():
    assert credential_ref("project-a", "profile") != credential_ref("project-b", "profile")
    assert len(credential_ref("project-a", "profile")) == 40


def test_no_queued_item(engine, db, tmp_path):
    from aegisflow.delivery.repositories import run_repository_operation

    assert not run_repository_operation(
        engine, data_dir=tmp_path, transport_for=lambda p: Transport(p), github_for=lambda p: GitHubClient(p)
    )


def git(path, *args):
    env = os.environ | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return (
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=path,
            env=env,
            check=True,
            capture_output=True,
            timeout=30,
        )
        .stdout.decode()
        .strip()
    )


@pytest.fixture
def setup_repo(engine, db, make_project, bind_repository, tmp_path):
    project = make_project("one")
    repo = bind_repository(
        project, identity="https://github.com/example/repo", status="cloning", clone_path=None
    )
    with engine.begin() as conn:
        conn.execute(
            update(repository_profile)
            .where(repository_profile.c.project_id == project)
            .values(can_read=True, can_push=True, can_open_pr=True)
        )
        conn.execute(
            insert(repository_operation).values(
                project_id=project,
                id="operation",
                repository_id=repo,
                action="clone",
                status="running",
                epoch=0,
                previous_status="registered",
            )
        )
        conn.execute(
            insert(outbox).values(
                project_id=project,
                topic="repository.clone",
                dedupe_key="one",
                payload={"repositoryId": repo, "operationId": "operation"},
            )
        )
    save_token(tmp_path, credential_ref(project, repo), "gh" + "s_" + "a" * 30)
    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "-b", "main")
    git(remote, "config", "user.name", "Test")
    git(remote, "config", "user.email", "test@example.invalid")
    (remote / "sample.txt").write_text("sample")
    git(remote, "add", "sample.txt")
    git(remote, "commit", "-m", "initial")
    bare = tmp_path / "remote.git"
    git(tmp_path, "clone", "--bare", str(remote), str(bare))
    return project, repo, remote, bare


def factories(bare, *, repo_id=42, read=True, push=True):
    def response(request):
        return httpx.Response(
            200,
            json={
                "id": repo_id,
                "default_branch": "main",
                "private": True,
                "archived": False,
                "permissions": {"pull": read, "push": push},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(response))
    return (
        lambda token: Transport(token, allow_file=True, url_for=lambda _: str(bare)),
        lambda token: GitHubClient(token, client=client),
    )


def run(engine, tmp_path, bare, **options):
    transport, github = factories(bare, **options)
    return run_repository_operation(engine, data_dir=tmp_path, transport_for=transport, github_for=github)


@pytest.mark.parametrize("failure_count", [2, 3])
def test_repository_read_retries_network_errors(engine, setup_repo, tmp_path, monkeypatch, failure_count):
    from aegisflow.delivery import repositories
    from aegisflow.delivery.github_api import GitHubFailed

    project, repo, _, bare = setup_repo
    transport, github = factories(bare)
    client = github(tmp_path / "github" / credential_ref(project, repo) / "token")
    original = client.repository
    calls = []

    def read(remote, **kwargs):
        calls.append(1)
        if len(calls) <= failure_count:
            raise GitHubFailed("network_failed")
        return original(remote, **kwargs)

    monkeypatch.setattr(client, "repository", read)
    monkeypatch.setattr(repositories, "_wait_retry", lambda *_: True, raising=False)
    assert run_repository_operation(
        engine, data_dir=tmp_path, transport_for=transport, github_for=lambda _: client
    )
    with engine.connect() as conn:
        operation = conn.execute(select(repository_operation)).one()
    assert len(calls) == 3
    assert operation.error_code == ("network_failed" if failure_count == 3 else None)


@pytest.mark.parametrize("code", ["auth_failed", "not_found"])
def test_repository_read_does_not_retry_permanent_errors(engine, setup_repo, tmp_path, code, monkeypatch):
    from aegisflow.delivery.github_api import GitHubFailed

    _, _, _, bare = setup_repo
    transport, github = factories(bare)
    client = github(None)
    calls = []

    def fail(_, **_kwargs):
        calls.append(1)
        raise GitHubFailed(code)

    monkeypatch.setattr(client, "repository", fail)
    assert run_repository_operation(
        engine, data_dir=tmp_path, transport_for=transport, github_for=lambda _: client
    )
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == code
    assert len(calls) == 1


def test_stop_during_retry_leaves_operation_queued(engine, setup_repo, tmp_path, monkeypatch):
    from aegisflow.delivery import repositories
    from aegisflow.delivery.github_api import GitHubFailed

    _, _, _, bare = setup_repo
    transport, github = factories(bare)
    client = github(None)
    calls = []
    stopped = [False]

    def fail(_, **_kwargs):
        calls.append(1)
        raise GitHubFailed("network_failed")

    def wait(_, stop):
        stopped[0] = True
        return not stop()

    monkeypatch.setattr(client, "repository", fail)
    monkeypatch.setattr(repositories, "_wait_retry", wait, raising=False)
    assert not run_repository_operation(
        engine,
        data_dir=tmp_path,
        transport_for=transport,
        github_for=lambda _: client,
        stop=lambda: stopped[0],
    )
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().status == "running"
        assert conn.execute(select(outbox)).one().done_at is None
    assert len(calls) == 1


def test_retry_wait_exits_promptly_on_stop():
    from aegisflow.delivery.repositories import _wait_retry

    stopped, entered = Event(), Event()
    result = []

    def stop():
        entered.set()
        return stopped.is_set()

    thread = Thread(target=lambda: result.append(_wait_retry(5, stop)))
    thread.start()
    assert entered.wait(1)
    stopped.set()
    thread.join(1)
    assert not thread.is_alive()
    assert result == [False]


def test_fetch_retries_network_without_repeating_repository_read(engine, setup_repo, tmp_path, monkeypatch):
    from aegisflow.delivery import repositories
    from aegisflow.delivery.transport import TransportFailed

    _, _, _, bare = setup_repo
    transport, github = factories(bare)
    instance = transport(None)
    original = instance.fetch
    calls = []

    def fetch(*args):
        calls.append(1)
        if len(calls) < 3:
            raise TransportFailed("network_failed")
        return original(*args)

    monkeypatch.setattr(instance, "fetch", fetch)
    monkeypatch.setattr(repositories, "_wait_retry", lambda *_: True, raising=False)
    assert run_repository_operation(
        engine, data_dir=tmp_path, transport_for=lambda _: instance, github_for=github
    )
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().status == "succeeded"
    assert len(calls) == 3


def test_clone_and_sync(engine, setup_repo, tmp_path, make_request):
    project, repo, remote, bare = setup_repo
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        row = conn.execute(select(repository_binding)).one()
    assert row.status == "ready"
    from aegisflow.context.source_tree import SourceTree
    from aegisflow.execution.stage_context import find_clone

    request_id = make_request(project)
    with engine.connect() as conn:
        clone = find_clone(conn, project, request_id, tmp_path)
    assert clone is not None
    assert SourceTree(clone, row.remote_sha).read("sample.txt") == b"sample"
    (remote / "sample.txt").write_text("updated")
    git(remote, "commit", "-am", "update")
    git(remote, "push", str(bare), "main")
    with engine.begin() as conn:
        conn.execute(
            update(repository_binding).where(repository_binding.c.id == repo).values(status="syncing")
        )
        conn.execute(
            insert(repository_operation).values(
                project_id=project,
                id="sync",
                repository_id=repo,
                action="sync",
                status="running",
                epoch=0,
                previous_status="ready",
            )
        )
        conn.execute(
            insert(outbox).values(
                project_id=project,
                topic="repository.sync",
                dedupe_key="sync",
                payload={"repositoryId": repo, "operationId": "sync"},
            )
        )
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        row = conn.execute(select(repository_binding)).one()
    assert git(tmp_path / row.clone_path, "show", f"{row.remote_sha}:sample.txt") == "updated"


def test_interrupted_rename_retries(engine, setup_repo, tmp_path, monkeypatch):
    from aegisflow.delivery import repositories

    _, repo, _, bare = setup_repo

    class Crash(BaseException):
        pass

    rename = repositories.os.rename
    monkeypatch.setattr(repositories.os, "rename", lambda *_: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        run(engine, tmp_path, bare)
    assert not (tmp_path / "clones" / repo).exists()
    monkeypatch.setattr(repositories.os, "rename", rename)
    assert run(engine, tmp_path, bare)
    assert (tmp_path / "clones" / repo / "objects").is_dir()


def test_identity_change_prevents_git(engine, setup_repo, tmp_path):
    _, _, _, bare = setup_repo
    with engine.begin() as conn:
        conn.execute(update(repository_binding).values(github_repo_id=41))
    transport, github = factories(bare)

    def forbidden(_):
        raise AssertionError("transport should not be created")

    assert run_repository_operation(engine, data_dir=tmp_path, transport_for=forbidden, github_for=github)
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "repository_identity_changed"
        assert conn.execute(select(repository_binding)).one().status == "permission_denied"


def test_missing_token(engine, setup_repo, tmp_path):
    project, repo, _, bare = setup_repo
    (tmp_path / "github" / credential_ref(project, repo) / "token").unlink()
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "credential_missing"


def test_epoch_changes_during_fetch(engine, setup_repo, tmp_path):
    _, _, _, bare = setup_repo
    transport, github = factories(bare)

    class ChangingTransport(Transport):
        def fetch(self, repo, remote, branch, into, *, timeout=1800):
            with engine.begin() as conn:
                conn.exec_driver_sql("SET LOCAL lock_timeout = '1s'")
                conn.execute(update(repository_binding).values(epoch=1))
            return super().fetch(repo, remote, branch, into)

    assert run_repository_operation(
        engine,
        data_dir=tmp_path,
        transport_for=lambda token: ChangingTransport(token, allow_file=True, url_for=lambda _: str(bare)),
        github_for=github,
    )
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "stale_epoch"


def test_two_workers_fetch_once(engine, setup_repo, tmp_path):
    _, repo, _, bare = setup_repo
    barrier = Barrier(2)
    calls = []
    _, github = factories(bare)

    class CountingTransport(Transport):
        def fetch(self, repo, remote, branch, into, *, timeout=1800):
            calls.append(1)
            return super().fetch(repo, remote, branch, into)

    def worker():
        barrier.wait(timeout=10)
        return run_repository_operation(
            engine,
            data_dir=tmp_path,
            transport_for=lambda token: CountingTransport(
                token, allow_file=True, url_for=lambda _: str(bare)
            ),
            github_for=github,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(results) == [False, True]
    assert len(calls) == 1
    assert (tmp_path / "clones" / repo / "objects").is_dir()


def test_permissions_are_intersection(engine, setup_repo, tmp_path):
    _, _, _, bare = setup_repo
    with engine.begin() as conn:
        conn.execute(update(repository_profile).values(can_push=False))
    assert run(engine, tmp_path, bare, push=True)
    with engine.connect() as conn:
        permissions = conn.execute(select(repository_binding)).one().permissions
    assert permissions == {"can_read": True, "can_push": False, "can_open_pr": True}


@pytest.mark.parametrize(
    "kind,code",
    [
        ("github", "rate_limited"),
        ("transport", "auth_failed"),
        ("git", "git_failed"),
        ("credential", "credential_rejected"),
        ("unexpected", "operation_crashed"),
    ],
)
def test_error_code_reaches_operation(engine, setup_repo, tmp_path, kind, code):
    from aegisflow.delivery.credentials import CredentialRejected
    from aegisflow.delivery.git import GitFailed
    from aegisflow.delivery.github_api import GitHubFailed
    from aegisflow.delivery.transport import TransportFailed

    _, _, _, bare = setup_repo
    transport, github = factories(bare)

    def fail(_):
        if kind == "unexpected":
            raise RuntimeError("private details")
        raise {
            "github": GitHubFailed,
            "transport": TransportFailed,
            "git": GitFailed,
            "credential": CredentialRejected,
        }[kind](code)

    assert run_repository_operation(
        engine,
        data_dir=tmp_path,
        transport_for=fail if kind != "github" else transport,
        github_for=fail if kind == "github" else github,
    )
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == code


def test_two_repositories_do_not_block(engine, setup_repo, tmp_path, make_project, bind_repository):
    _, _, _, bare = setup_repo
    project = make_project("two")
    repo = bind_repository(
        project, identity="https://github.com/example/other", status="cloning", clone_path=None
    )
    with engine.begin() as conn:
        conn.execute(
            update(repository_profile)
            .where(repository_profile.c.project_id == project)
            .values(can_read=True, can_push=True, can_open_pr=True)
        )
        conn.execute(
            insert(repository_operation).values(
                project_id=project,
                id="other",
                repository_id=repo,
                action="clone",
                status="running",
                epoch=0,
                previous_status="registered",
            )
        )
        conn.execute(
            insert(outbox).values(
                project_id=project,
                topic="repository.clone",
                dedupe_key="other",
                payload={"repositoryId": repo, "operationId": "other"},
            )
        )
    save_token(tmp_path, credential_ref(project, repo), "gh" + "s_" + "b" * 30)
    barrier = Barrier(2)
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "id": 43 if req.url.path.endswith("/other") else 42,
                    "default_branch": "main",
                    "private": True,
                    "archived": False,
                    "permissions": {"pull": True, "push": True},
                },
            )
        )
    )

    def github(token):
        return GitHubClient(token, client=client)

    class ConcurrentTransport(Transport):
        def fetch(self, repo, remote, branch, into, *, timeout=1800):
            barrier.wait(timeout=10)
            return super().fetch(repo, remote, branch, into)

    def worker():
        return run_repository_operation(
            engine,
            data_dir=tmp_path,
            transport_for=lambda token: ConcurrentTransport(
                token, allow_file=True, url_for=lambda _: str(bare)
            ),
            github_for=github,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        assert [f.result(timeout=30) for f in futures] == [True, True]
    with engine.connect() as conn:
        assert all(row.status == "succeeded" for row in conn.execute(select(repository_operation)))


def test_token_never_persisted_or_logged(engine, setup_repo, tmp_path, caplog):
    from aegisflow.db.tables import event

    project, repo, _, bare = setup_repo
    token = "gh" + "s_" + "a" * 30
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        rows = [
            str(row)
            for table in (outbox, event, repository_operation, repository_binding)
            for row in conn.execute(select(table))
        ]
    assert all(token not in row for row in rows)
    assert token not in caplog.text


def test_symlink_clone_root_is_rejected(engine, setup_repo, tmp_path):
    _, _, _, bare = setup_repo
    other = tmp_path / "other-root"
    other.mkdir()
    (tmp_path / "clones").symlink_to(other, target_is_directory=True)
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "clone_invalid"
    assert not list(other.iterdir())


def test_denied_profile_read_prevents_git(engine, setup_repo, tmp_path):
    _, _, _, bare = setup_repo
    with engine.begin() as conn:
        conn.execute(update(repository_profile).values(can_read=False))
    _, github = factories(bare)

    def forbidden(_):
        raise AssertionError("transport called")

    assert run_repository_operation(engine, data_dir=tmp_path, transport_for=forbidden, github_for=github)
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "read_required"


def test_stale_epoch_before_network(engine, setup_repo, tmp_path):
    with engine.begin() as conn:
        conn.execute(update(repository_binding).values(epoch=1))

    def forbidden(_):
        raise AssertionError("network called")

    assert run_repository_operation(engine, data_dir=tmp_path, transport_for=forbidden, github_for=forbidden)
    with engine.connect() as conn:
        assert conn.execute(select(repository_operation)).one().error_code == "stale_epoch"


def test_existing_clone_appearing_during_rename_is_fetched(engine, setup_repo, tmp_path, monkeypatch):
    from aegisflow.delivery import repositories
    from aegisflow.delivery.git import run_git

    _, repo, _, bare = setup_repo

    def appeared(source, final):
        final.mkdir()
        run_git(final, "init", "--bare", "-q")
        raise FileExistsError()

    monkeypatch.setattr(repositories.os, "rename", appeared)
    assert run(engine, tmp_path, bare)
    with engine.connect() as conn:
        row = conn.execute(select(repository_binding)).one()
    assert git(tmp_path / "clones" / repo, "show", f"{row.remote_sha}:sample.txt") == "sample"


def test_unknown_repository_reconciliation_is_unknown(engine, tmp_path):
    from types import SimpleNamespace

    from aegisflow.delivery.repositories import reconciliation_lookup

    operation = SimpleNamespace(
        kind="push",
        receipt={
            "repository_id": "missing",
            "owner": "example",
            "name": "repo",
            "branch": "branch",
            "base_branch": "main",
            "expected": None,
            "github_repo_id": 1,
        },
        head_sha="a" * 40,
    )
    assert reconciliation_lookup(engine, data_dir=tmp_path, operation=operation)[0] == "unknown"
