from typing import Any

from sqlalchemy import insert, select, text, update

from aegisflow.db import tables
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.github_api import GitHubFailed, PullInfo, RepoInfo
from aegisflow.delivery.protection import Protection
from aegisflow.orchestration.pull_watch import PullWatch


def test_failure_waits_per_repository_and_network_has_no_request_lock(
    engine, db, tmp_path, make_project, make_request, bind_repository, caplog
):
    sha = "a" * 40
    projects = [make_project("bad"), make_project("good")]
    requests = []
    for project in projects:
        repo = bind_repository(project)
        rid = make_request(project, status="pr_open", head_sha=sha, base_sha=sha)
        requests.append(rid)
        save_token(tmp_path, credential_ref(project, repo), "gh" + "s_" + "x" * 30)
        with engine.begin() as conn:
            conn.execute(
                insert(tables.external_operation).values(
                    project_id=project,
                    id="op",
                    request_id=rid,
                    kind="pull_request",
                    status="confirmed",
                    head_sha=sha,
                    base_sha=sha,
                    receipt={
                        "repository_id": repo,
                        "github_repo_id": 1,
                        "owner": "example",
                        "name": "repo",
                        "base_branch": "main",
                        "number": 1,
                    },
                )
            )
    calls = []

    class Github:
        def repository(self, remote):
            calls.append(1)
            if len(calls) == 1:
                raise GitHubFailed("rate_limited", retry_after=120)
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                conn.execute(
                    update(tables.request).where(tables.request.c.id.in_(requests)).values(title="changed")
                )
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
                url="https://github.com/example/repo/pull/1",
                state="open",
                merged=False,
                draft=True,
                head_sha=sha,
                head_ref="branch",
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

    now = [1000.0]

    def github_factory(_):
        return Github()

    def transport_factory(_):
        return Transport()

    github_factory_any: Any = github_factory
    transport_factory_any: Any = transport_factory
    watch = PullWatch(
        engine,
        data_dir=tmp_path,
        clock=lambda: now[0],
        github_for=github_factory_any,
        transport_for=transport_factory_any,
    )
    assert watch()
    assert watch()
    assert not watch()
    with engine.connect() as conn:
        assert (
            conn.scalar(select(tables.request.c.title).where(tables.request.c.id == requests[1])) == "changed"
        )
        assert len(conn.execute(select(tables.pr_check)).all()) == 4
        events = conn.execute(select(tables.event.c.payload)).all()
    assert ("gh" + "s_" + "x" * 30) not in str(events) + caplog.text
    now[0] += 120
    assert watch()
    assert len(calls) == 3


def test_missing_token_waits_and_writes_nothing(
    engine, db, tmp_path, make_project, make_request, bind_repository, caplog
):
    sha = "a" * 40
    project = make_project("no-token")
    repo = bind_repository(project)
    rid = make_request(project, status="pr_open", head_sha=sha, base_sha=sha)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project,
                id="op",
                request_id=rid,
                kind="pull_request",
                status="confirmed",
                head_sha=sha,
                base_sha=sha,
                receipt={"repository_id": repo},
            )
        )

    def forbidden(_):
        raise AssertionError("network")

    now = [1000.0]
    broken: Any = forbidden
    watch = PullWatch(
        engine, data_dir=tmp_path, clock=lambda: now[0], github_for=broken, transport_for=broken
    )
    assert watch()
    assert "watch_failed" not in caplog.text and "pull_watch" in caplog.text
    now[0] += 59
    assert not watch()
    now[0] += 1
    assert watch()
    now[0] += 60
    assert not watch()  # lần sau chờ gấp đôi
    with engine.connect() as conn:
        assert conn.execute(select(tables.pr_check)).all() == []
