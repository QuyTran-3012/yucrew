from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.github_api import GitHubFailed, PullInfo, RepoInfo
from aegisflow.delivery.merge_state import intend_merge
from aegisflow.delivery.protection import Protection
from aegisflow.delivery.transport import TransportFailed
from aegisflow.orchestration.close_cycle import CloseCycle
from aegisflow.orchestration.merge_cycle import MergeCycle
from tests.api.test_decisions import add_pr_artifacts
from tests.delivery import test_merge

trees = test_merge.trees


@pytest.fixture
def case(engine, db, tmp_path, trees, make_project, seed_gate, add_artifact, bind_repository, settings):
    p = make_project("merge")
    repo = bind_repository(p, github_repo_id=1, identity="https://github.com/example/repo")
    clone = tmp_path / "clones" / repo
    clone.parent.mkdir()
    trees.clone.rename(clone)
    trees.clone = clone
    seeded = seed_gate(p, "pr", base_sha=trees.base, head_sha=trees.head)
    add_pr_artifacts(engine, add_artifact, seeded)
    receipt = dict(
        repository_id=repo,
        github_repo_id=1,
        owner="example",
        name="repo",
        branch="topic",
        base_branch="main",
        number=7,
    )
    # Base chưa merge; fake endpoint thực hiện side effect lên bare remote.
    from aegisflow.delivery.git import run_git

    run_git(trees.remote, "update-ref", "refs/heads/main", trees.base)
    with engine.begin() as conn:
        conn.execute(update(t.gate).values(digest="c" * 64))
        conn.execute(update(t.request).values(merge={"state": "waiting_github"}))
        for artifact in conn.execute(select(t.artifact)).all():
            content = dict(artifact.content) if isinstance(artifact.content, dict) else None
            if content is not None:
                if "head_sha" in content:
                    content["head_sha"] = trees.head
                if "base_sha" in content:
                    content["base_sha"] = trees.base
                conn.execute(
                    update(t.artifact)
                    .where(t.artifact.c.id == artifact.id)
                    .values(content=content, head_sha=trees.head)
                )
        conn.execute(update(t.pr_check).values(head_sha=trees.head))
        conn.execute(insert(t.actor).values(id="merge-owner", name="Owner", kind="owner"))
        conn.execute(insert(t.audit_log).values(action="backup.rehearsed", detail={}))
        conn.execute(
            insert(t.external_operation).values(
                project_id=p,
                id="pull",
                request_id=seeded.request_id,
                kind="pull_request",
                status="confirmed",
                head_sha=trees.head,
                base_sha=trees.base,
                receipt=receipt,
            )
        )
    from aegisflow.api.commands import Recorded
    from aegisflow.api.decisions import DecisionBody, decide
    from aegisflow.api.sessions import Actor
    from aegisflow.db.engine import etag_of
    from tests.orchestration.conftest import REGISTRY

    enabled = settings.model_copy(update={"github": "real", "merge": "on", "data_dir": tmp_path})
    with engine.begin() as conn:
        approved = decide(
            conn,
            Actor(id="merge-owner", kind="owner"),
            DecisionBody(
                gateRunId=seeded.gate_run_id,
                gate=GateKind.PR,
                revision=1,
                digest="c" * 64,
                decision="approve",
            ),
            registry=REGISTRY,
            settings=enabled,
            project_id=p,
            request_id=seeded.request_id,
            if_match=etag_of(seeded.gate_run_id, 1),
            now=datetime.now(UTC),
        )
        assert isinstance(approved, Recorded)
    token = "gh" + "s_" + "x" * 30
    save_token(tmp_path, credential_ref(p, repo), token)
    c = SimpleNamespace(
        p=p,
        r=seeded.request_id,
        repo=repo,
        gate=seeded.gate_run_id,
        trees=trees,
        calls=[],
        reads=[],
        receipt=receipt,
        mode="normal",
        checks={"ci": "success", "security": "success"},
        bypass=False,
        now=[1000.0],
        merged=False,
        pull_head=trees.head,
        fetch_fail=False,
        draft=False,
        ready_calls=[],
        network_hook=lambda: None,
    )

    class Github:
        def repository(self, remote):
            c.network_hook()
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
            c.network_hook()
            c.reads.append(1)
            return PullInfo(
                number=7,
                url="https://github.com/example/repo/pull/7",
                state="closed" if c.merged else "open",
                merged=c.merged,
                draft=c.draft,
                head_sha=c.pull_head,
                head_ref="topic",
                head_repo_id=1,
                base_ref="main",
                base_sha=trees.base,
                merge_commit_sha=trees.sha if c.merged else None,
            )

        def mark_ready(self, remote, pull):
            c.network_hook()
            with engine.connect() as conn:
                operation = conn.execute(
                    select(t.external_operation).where(t.external_operation.c.kind == "merge")
                ).one()
                assert operation.status == "intended"
            c.ready_calls.append(1)
            c.draft = False

        def protection(self, remote, branch):
            return Protection(
                required=("ci", "security"),
                strict=True,
                bypassable=c.bypass,
                merge_queue=False,
                readable=True,
            )

        def check_states(self, remote, sha):
            return c.checks

        def squash(self, remote, number, **kwargs):
            c.network_hook()
            c.calls.append(kwargs)
            assert kwargs["head_sha"] == trees.head
            if c.mode in ("not_mergeable", "head_changed", "invalid"):
                raise GitHubFailed(c.mode)
            if c.mode != "lost_open":
                c.merged = True
                run_git(trees.remote, "update-ref", "refs/heads/main", trees.sha)
            if c.mode.startswith("lost"):
                raise GitHubFailed("unknown_outcome")
            if c.mode == "die_after":
                raise SystemExit()
            return trees.sha

    fetch = trees.transport.fetch

    def fetch_checked(*args, **kwargs):
        c.network_hook()
        if c.fetch_fail:
            raise TransportFailed("transport_failed")
        return fetch(*args, **kwargs)

    trees.transport.fetch = fetch_checked
    c.github = Github()
    c.settings = settings.model_copy(update={"github": "real", "merge": "on", "data_dir": tmp_path})
    c.cycle = lambda: MergeCycle(
        engine,
        c.settings,
        data_dir=tmp_path,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: trees.transport,
    )
    c.worker = c.cycle()
    return c


def request_row(engine, c):
    with engine.connect() as conn:
        return conn.execute(select(t.request).where(t.request.c.id == c.r)).one()


def operation(engine):
    with engine.connect() as conn:
        return conn.execute(select(t.external_operation).where(t.external_operation.c.kind == "merge")).one()


def test_close_pr_confirms_only_after_github_closes(engine, case, caplog):
    c = case
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                id="close-intent",
                request_id=c.r,
                kind="close_pr",
                status="intended",
                base_sha=c.trees.base,
                head_sha=c.trees.head,
                receipt={**c.receipt, "reason": "owner requested close", "actor_id": "merge-owner"},
            )
        )

    def close_pull(remote, number):
        c.calls.append("close")
        c.merged = False
        return c.github.get_pull(remote, number).model_copy(update={"state": "closed"})

    c.github.close_pull = close_pull
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    with engine.connect() as conn:
        intent = conn.execute(
            select(t.external_operation).where(t.external_operation.c.id == "close-intent")
        ).one()
        events = conn.execute(
            select(t.event.c.type, t.event.c.payload).where(t.event.c.project_id == c.p)
        ).all()
    assert intent.status == "confirmed"
    assert row.status == "cancelled" and row.policy_epoch == 1
    assert any(kind == "request.pr_closed" for kind, _ in events)
    assert "owner requested close" not in str(events) + caplog.text
    assert c.calls == ["close"]


def test_close_pr_reconciles_lost_response_before_retry(engine, case):
    c = case
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                id="close-intent",
                request_id=c.r,
                kind="close_pr",
                status="unknown",
                base_sha=c.trees.base,
                head_sha=c.trees.head,
                receipt={**c.receipt, "reason": "owner request", "actor_id": "merge-owner"},
            )
        )
    c.merged = False
    c.github.get_pull = lambda remote, number: PullInfo(
        number=7,
        url="https://github.com/example/repo/pull/7",
        state="closed",
        merged=False,
        draft=False,
        head_sha=c.trees.head,
        head_ref="topic",
        head_repo_id=1,
        base_ref="main",
        base_sha=c.trees.base,
    )
    c.github.close_pull = lambda *_: (_ for _ in ()).throw(AssertionError("must reconcile first"))
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    assert request_row(engine, c).status == "cancelled"
    with engine.connect() as conn:
        intent = conn.execute(
            select(t.external_operation).where(t.external_operation.c.id == "close-intent")
        ).one()
    assert intent.status == "confirmed"


def test_external_merge_requires_exact_tuple_and_matching_tree(engine, case):
    c = case
    c.merged = True
    from aegisflow.delivery.git import run_git

    run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    assert row.status == "merged"
    assert row.merge["source"] == "external" and row.merge["verification"] == "verified"
    with engine.connect() as conn:
        assert conn.scalar(select(t.system_record.c.id).where(t.system_record.c.kind == "merge_receipt"))


def test_external_merge_without_approval_has_no_receipt(engine, case):
    c = case
    c.merged = True
    from aegisflow.delivery.git import run_git

    run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
    with engine.begin() as conn:
        conn.execute(t.approval.delete().where(t.approval.c.request_id == c.r))
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    assert row.merge["source"] == "external" and row.merge["verification"] == "verified"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.system_record.c.id).where(t.system_record.c.kind == "merge_receipt")) is None
        )


def test_close_refusal_is_failed_and_visible_as_reason(engine, case):
    c = case
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                id="close-refused",
                request_id=c.r,
                kind="close_pr",
                status="intended",
                base_sha=c.trees.base,
                head_sha=c.trees.head,
                receipt={**c.receipt, "reason": "owner", "actor_id": "merge-owner"},
            )
        )
    c.github.close_pull = lambda *_: (_ for _ in ()).throw(GitHubFailed("forbidden"))
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    with engine.connect() as conn:
        intent = conn.execute(
            select(t.external_operation).where(t.external_operation.c.id == "close-refused")
        ).one()
    assert intent.status == "failed"
    assert intent.receipt["code"] == "forbidden"
    assert "forbidden" not in str(row.merge)
    assert row.status == "pr_open"


def close_cycle(engine, c):
    return CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )


def add_operation(engine, c, **values):
    row = dict(
        project_id=c.p,
        id="close",
        request_id=c.r,
        kind="close_pr",
        status="intended",
        base_sha=c.trees.base,
        head_sha=c.trees.head,
        receipt={**c.receipt, "reason": "owner", "actor_id": "merge-owner"},
    )
    with engine.begin() as conn:
        conn.execute(insert(t.external_operation).values(row | values))


@pytest.mark.parametrize("when", ["before", "during"])
def test_merged_before_the_close_stays_merged(engine, case, when):
    from aegisflow.delivery.git import run_git

    c = case
    run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
    add_operation(engine, c)
    c.merged = when == "before"

    def close_pull(remote, number):
        c.merged = True
        return c.github.get_pull(remote, number)

    c.github.close_pull = close_pull
    assert close_cycle(engine, c)()
    row = request_row(engine, c)
    assert (row.status, row.merge["state"], row.merge["sha"]) == ("merged", "merged", c.trees.sha)
    assert (row.merge["source"], row.merge["verification"]) == ("external", "verified")
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.external_operation.c.status).where(t.external_operation.c.id == "close"))
            == "failed"
        )


def test_an_older_delivery_of_the_same_pull_request_is_not_compared(engine, case):
    from aegisflow.delivery.git import run_git

    c = case
    c.merged = True
    run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
    old = datetime(2026, 1, 1, tzinfo=UTC)
    add_operation(
        engine,
        c,
        id="older",
        kind="pull_request",
        status="confirmed",
        head_sha="e" * 40,
        receipt=c.receipt,
        created_at=old,
    )
    assert close_cycle(engine, c)()
    assert request_row(engine, c).merge["verification"] == "verified"


def test_a_close_right_after_an_observation_does_not_wait(engine, case):
    c = case
    c.github.close_pull = lambda remote, number: c.github.get_pull(remote, number).model_copy(
        update={"state": "closed"}
    )
    cycle = close_cycle(engine, c)
    assert cycle() and request_row(engine, c).status == "pr_open"
    add_operation(engine, c)
    assert cycle() and request_row(engine, c).status == "cancelled"


def test_closed_on_github_without_us_stays_open_until_the_owner_closes(engine, case):
    c = case
    read = c.github.get_pull
    c.github.get_pull = lambda remote, number: read(remote, number).model_copy(update={"state": "closed"})
    cycle = close_cycle(engine, c)
    assert cycle() and request_row(engine, c).status == "pr_open"
    add_operation(engine, c)
    assert cycle() and request_row(engine, c).status == "cancelled"


def test_external_merge_with_unknown_owned_merge_is_left_alone(engine, case):
    c = case
    c.merged = True
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                id="merge-unknown",
                request_id=c.r,
                kind="merge",
                status="unknown",
                base_sha=c.trees.base,
                head_sha=c.trees.head,
                receipt=c.receipt,
            )
        )
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    assert request_row(engine, c).status == "pr_open"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.system_record.c.id).where(t.system_record.c.kind == "merge_receipt")) is None
        )


def test_external_merge_with_changed_head_is_unverified(engine, case):
    c = case
    c.merged = True
    c.pull_head = "d" * 40
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    assert row.merge["source"] == "external" and row.merge["verification"] == "external_unverified"


def test_external_merge_fetch_failure_records_nothing(engine, case):
    c = case
    c.merged = True
    c.fetch_fail = True
    from aegisflow.delivery.git import run_git

    run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    assert request_row(engine, c).status == "pr_open"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.system_record.c.id).where(t.system_record.c.kind == "merge_receipt")) is None
        )


def test_external_merge_with_extra_tree_change_is_unverified(engine, case):
    from aegisflow.delivery.git import commit_tree, run_git

    c = case
    c.merged = True
    blob = run_git(c.trees.remote, "hash-object", "-w", "--stdin", input=b"extra").decode().strip()
    tree = run_git(c.trees.remote, "mktree", input=f"100644 blob {blob}\tfile\n".encode()).decode().strip()
    changed = commit_tree(c.trees.remote, tree, c.trees.sha, message="extra change", at=datetime.now(UTC))
    run_git(c.trees.remote, "update-ref", "refs/heads/main", changed)
    original_get = c.github.get_pull

    def changed_pull(remote, number):
        return original_get(remote, number).model_copy(update={"merge_commit_sha": changed})

    c.github.get_pull = changed_pull
    cycle = CloseCycle(
        engine,
        c.settings,
        data_dir=c.settings.data_dir,
        clock=lambda: c.now[0],
        github_for=lambda _: c.github,
        transport_for=lambda _: c.trees.transport,
    )
    assert cycle()
    row = request_row(engine, c)
    assert row.merge["source"] == "external" and row.merge["verification"] == "external_unverified"


def test_two_close_cycles_call_github_once(engine, case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    c = case
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                id="close-race",
                request_id=c.r,
                kind="close_pr",
                status="intended",
                base_sha=c.trees.base,
                head_sha=c.trees.head,
                receipt={**c.receipt, "reason": "owner", "actor_id": "merge-owner"},
            )
        )

    def close_pull(remote, number):
        c.calls.append("close")
        return PullInfo(
            number=7,
            url="https://github.com/example/repo/pull/7",
            state="closed",
            merged=False,
            draft=False,
            head_sha=c.trees.head,
            head_ref="topic",
            head_repo_id=1,
            base_ref="main",
            base_sha=c.trees.base,
        )

    c.github.close_pull = close_pull
    barrier = Barrier(2, timeout=10)

    def run():
        cycle = CloseCycle(
            engine,
            c.settings,
            data_dir=c.settings.data_dir,
            clock=lambda: c.now[0],
            github_for=lambda _: c.github,
            transport_for=lambda _: c.trees.transport,
        )
        barrier.wait()
        return cycle()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(), range(2)))
    assert any(results)
    with engine.connect() as conn:
        intent = conn.execute(
            select(t.external_operation).where(t.external_operation.c.id == "close-race")
        ).one()
    assert intent.status == "confirmed"
    assert request_row(engine, c).status == "cancelled"
    assert c.calls == ["close"]


def test_normal_squash_one_receipt_and_no_row_lock(engine, case, caplog):
    c = case

    def unlocked():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
            conn.execute(select(t.request).where(t.request.c.id == c.r).with_for_update(nowait=True)).one()

    c.network_hook = unlocked
    assert c.worker()
    assert len(c.calls) == 1 and c.trees.sha != c.trees.head
    row = request_row(engine, c)
    assert (row.status, row.merge["sha"], row.merge["verification"]) == ("merged", c.trees.sha, "verified")
    assert not c.worker()
    with engine.connect() as conn:
        records = conn.execute(select(t.system_record).where(t.system_record.c.kind == "merge_receipt")).all()
        assert len(records) == 1
        clean = ("gh" + "s_" + "x" * 30) not in str(conn.execute(select(t.event)).all()) + str(
            conn.execute(select(t.external_operation)).all()
        ) + str(row) + str(records) + caplog.text
        assert clean


@pytest.mark.parametrize(
    "block",
    [
        "head",
        "inactive",
        "base",
        "bypass",
        "ci_pending",
        "ci_failure",
        "security_pending",
        "security_failure",
        "off",
        "restore",
        "service",
        "request",
        "binding",
        "digest",
        "revision",
        "close",
    ],
)
def test_blockers_never_merge(engine, case, block):
    c = case
    with engine.begin() as conn:
        if block == "head":
            c.pull_head = "d" * 40
        elif block == "close":
            conn.execute(
                insert(t.external_operation).values(
                    project_id=c.p,
                    id="close-intent",
                    request_id=c.r,
                    kind="close_pr",
                    base_sha=c.trees.base,
                    head_sha=c.trees.head,
                    status="intended",
                    receipt={"number": 7},
                )
            )
        elif block == "inactive":
            conn.execute(update(t.approval).values(active=False))
        elif block == "base":
            from aegisflow.delivery.git import run_git

            run_git(c.trees.remote, "update-ref", "refs/heads/main", c.trees.sha)
        elif block == "bypass":
            c.bypass = True
        elif "_" in block:
            name, state = block.split("_")
            c.checks[name] = state
        elif block == "off":
            c.worker.settings = c.settings.model_copy(update={"merge": "off"})
        elif block == "restore":
            conn.execute(t.audit_log.delete())
        elif block == "service":
            conn.execute(insert(t.service_state).values(singleton=True, paused=True))
        elif block == "request":
            conn.execute(update(t.request).values(status="paused", previous_status="pr_open"))
        elif block == "binding":
            conn.execute(update(t.repository_binding).values(status="disabled"))
        elif block == "digest":
            conn.execute(update(t.approval).values(digest="d" * 64))
        elif block == "revision":
            conn.execute(update(t.approval).values(revision=2))
    c.worker()
    assert len(c.calls) == 0
    assert request_row(engine, c).status != "merged"
    with engine.connect() as conn:
        assert (
            conn.execute(select(t.external_operation).where(t.external_operation.c.kind == "merge")).all()
            == []
        )


@pytest.mark.parametrize(
    "mode",
    ["not_mergeable", "head_changed", "invalid", "lost_open", "lost_merged", "die_after", "fetch_failed"],
)
def test_reconcile_never_resends_uncertain_merge(engine, case, mode):
    c = case
    c.mode = mode
    c.fetch_fail = mode == "fetch_failed"
    if mode == "die_after":
        with pytest.raises(SystemExit):
            c.worker()
    else:
        assert c.worker()
    assert len(c.calls) == 1
    if mode in ("not_mergeable", "head_changed", "invalid"):
        assert operation(engine).status == "failed"
        assert mode in request_row(engine, c).merge["reasons"]
        assert not c.worker()
        return
    if mode == "lost_open":
        assert operation(engine).status == "unknown"
        with engine.begin() as conn:
            conn.execute(
                update(t.external_operation)
                .where(t.external_operation.c.kind == "merge")
                .values(created_at=datetime.now(UTC) - timedelta(seconds=61))
            )
        c.now[0] += 61
        assert c.worker()
        assert operation(engine).status == "failed" and len(c.calls) == 1
        return
    c.fetch_fail = False
    c.worker = c.cycle()
    c.worker.settings = c.settings.model_copy(update={"merge": "off"})
    c.worker()
    assert len(c.calls) == 1 and operation(engine).status == "confirmed"
    assert request_row(engine, c).merge["sha"] == c.trees.sha


def test_intent_without_call_times_out_before_retry(engine, case):
    c = case
    with engine.begin() as conn:
        intend_merge(
            conn,
            project_id=c.p,
            request_id=c.r,
            base_sha=c.trees.base,
            head_sha=c.trees.head,
            receipt=c.receipt,
        )
    assert c.worker() and len(c.calls) == 0
    assert operation(engine).status in ("intended", "unknown")
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.kind == "merge")
            .values(created_at=datetime.now(UTC) - timedelta(seconds=61))
        )
    c.now[0] += 61
    assert c.worker() and operation(engine).status == "failed" and len(c.calls) == 0
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.kind == "merge")
            .values(settled_at=datetime.now(UTC) - timedelta(seconds=61))
        )
    c.now[0] += 121
    assert c.worker() and len(c.calls) == 1


def test_different_tree_is_recorded_unverified(engine, case):
    c = case
    from aegisflow.delivery.git import commit_tree, run_git

    blob = run_git(c.trees.remote, "hash-object", "-w", "--stdin", input=b"different").decode().strip()
    tree = run_git(c.trees.remote, "mktree", input=f"100644 blob {blob}\tfile\n".encode()).decode().strip()
    c.trees.sha = commit_tree(c.trees.remote, tree, c.trees.base, message="external", at=c.trees.at)
    assert c.worker()
    assert len(c.calls) == 1
    assert request_row(engine, c).merge["verification"] == "external_unverified"


def test_recovery_leaves_merge_to_cycle(engine, case):
    from aegisflow.orchestration.recovery import reconcile_operations

    c = case
    with engine.begin() as conn:
        intend_merge(
            conn,
            project_id=c.p,
            request_id=c.r,
            base_sha=c.trees.base,
            head_sha=c.trees.head,
            receipt=c.receipt,
        )
    lookups = []

    def lookup(row):
        lookups.append(row.kind)
        return "failed", None

    assert reconcile_operations(engine, lookup) == 0
    assert lookups == [] and len(c.calls) == 0
    assert operation(engine).status == "intended"


@pytest.mark.parametrize("action", ["cancel", "approve", "request_changes", "close"])
def test_commands_block_during_intent(engine, case, action, app):
    from aegisflow.api.commands import Blocked, CommandContext
    from aegisflow.api.controls import VersionBody, _control
    from aegisflow.api.decisions import ClosePrBody, DecisionBody, _close_pr, decide
    from aegisflow.api.sessions import Actor, SessionStore
    from aegisflow.db.engine import etag_of

    c = case
    actor = Actor(id="merge-owner", kind="owner")
    before = request_row(engine, c)
    with engine.begin() as conn:
        intend_merge(
            conn,
            project_id=c.p,
            request_id=c.r,
            base_sha=c.trees.base,
            head_sha=c.trees.head,
            receipt=c.receipt,
        )
    with engine.begin() as conn:
        if action == "cancel":
            ctx = CommandContext(
                engine=engine,
                sessions=SessionStore(engine),
                token="unused",
                actor=actor,
                project_id=c.p,
                idempotency_key="key",
                if_match=etag_of(c.r, before.revision),
                trace_id="test",
            )
            result = _control(
                ctx, app.state.registry, "cancel", c.r, VersionBody(revision=before.revision), conn
            )
        elif action == "close":
            result = _close_pr(
                c.p,
                c.r,
                ClosePrBody(gateRunId=c.gate, revision=1, digest="c" * 64, reason="close"),
                conn,
                actor=actor,
                if_match=etag_of(c.gate, 1),
                now=datetime.now(UTC),
            )
        else:
            result = decide(
                conn,
                actor,
                DecisionBody(
                    gateRunId=c.gate,
                    gate=GateKind.PR,
                    revision=1,
                    digest="c" * 64,
                    decision=action,
                    comment="change",
                ),
                registry=app.state.registry,
                settings=c.settings,
                project_id=c.p,
                request_id=c.r,
                if_match=etag_of(c.gate, 1),
                now=datetime.now(UTC),
            )
        assert result == Blocked(("merge_in_progress",))
    assert request_row(engine, c) == before and len(c.calls) == 0


def test_repository_cycle_merge_first_and_survives_failure(engine, case, monkeypatch, caplog):
    from aegisflow.orchestration import worker

    c = case
    order = []

    def merge():
        order.append("merge")
        raise ValueError("private")

    monkeypatch.setattr(worker, "MergeCycle", lambda *args, **kwargs: merge)
    for name in ("CloseCycle", "BaseCycle"):
        monkeypatch.setattr(worker, name, lambda *args, **kwargs: lambda: False)

    def repository(*args, **kwargs):
        order.append("repository")
        return True

    monkeypatch.setattr(worker, "run_repository_operation", repository)
    cycle = worker.RepositoryCycle(engine, settings=c.settings, data_dir=c.settings.data_dir)
    assert cycle() and order == ["merge", "repository"] and len(c.calls) == 0
    assert "private" not in caplog.text and "merge_cycle_failed" in caplog.text


def test_two_workers_only_one_merge(engine, case, caplog):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    c = case
    barrier = Barrier(2, timeout=10)

    def run():
        cycle = c.cycle()
        # Hai kết nối PostgreSQL thật cùng bắt đầu trước khi lấy khóa phiên.
        with engine.connect() as conn:
            conn.scalar(select(t.request.c.id).where(t.request.c.id == c.r))
            barrier.wait()
        return cycle()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        [future.result(timeout=20) for future in futures]
    assert len(c.calls) == 1 and request_row(engine, c).status == "merged"
    assert "merge_failed" not in caplog.text
    with engine.connect() as conn:
        assert (
            len(conn.execute(select(t.system_record).where(t.system_record.c.kind == "merge_receipt")).all())
            == 1
        )


def test_second_approved_request_observes_new_base(engine, case, make_request, add_gate):
    c = case
    second = make_request(
        c.p, status="pr_open", base_sha=c.trees.base, head_sha=c.trees.head, merge={"state": "waiting_github"}
    )
    gate = add_gate(c.p, second, "pr", "feature", digest="c" * 64)
    with engine.begin() as conn:
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        approval.update(
            id="second", request_id=second, target_id=second, gate_run_id=gate.gate_run_id, pr_number=8
        )
        conn.execute(insert(t.approval).values(**approval))
        conn.execute(
            insert(t.external_operation).values(
                project_id=c.p,
                request_id=second,
                id="pull-two",
                kind="pull_request",
                status="confirmed",
                head_sha=c.trees.head,
                base_sha=c.trees.base,
                receipt=c.receipt | {"number": 8},
            )
        )
    assert c.worker() and len(c.calls) == 1
    assert c.worker() and len(c.calls) == 1
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == second)).one()
        assert "base_moved" in row.merge["reasons"] and row.status == "pr_open"
        assert (
            conn.execute(
                select(t.external_operation).where(
                    t.external_operation.c.request_id == second, t.external_operation.c.kind == "merge"
                )
            ).all()
            == []
        )


@pytest.mark.parametrize("intent_first", [False, True])
def test_cancel_races_intent_in_both_orders(engine, case, app, monkeypatch, intent_first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.api.commands import Blocked, CommandContext, Recorded
    from aegisflow.api.controls import VersionBody, _control
    from aegisflow.api.sessions import Actor, SessionStore
    from aegisflow.db.engine import etag_of

    c = case
    barrier = Barrier(2, timeout=10)
    if intent_first:
        validate = c.worker.validate

        def synchronized(*args):
            result = validate(*args)
            barrier.wait()
            return result

        monkeypatch.setattr(c.worker, "validate", synchronized)
    else:
        reached = []

        def network():
            if not reached:
                reached.append(1)
                barrier.wait()

        c.network_hook = network

    def cancel():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            if not intent_first:
                conn.execute(select(t.request).where(t.request.c.id == c.r).with_for_update()).one()
            barrier.wait()
            ctx = CommandContext(
                engine=engine,
                sessions=SessionStore(engine),
                token="unused",
                actor=Actor(id="merge-owner", kind="owner"),
                project_id=c.p,
                idempotency_key="cancel",
                if_match=etag_of(c.r, 2),
                trace_id="test",
            )
            return _control(ctx, app.state.registry, "cancel", c.r, VersionBody(revision=2), conn)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(c.worker), pool.submit(cancel)
        first.result(timeout=20)
        result = second.result(timeout=20)
    assert len(c.calls) == int(intent_first)
    assert isinstance(result, Blocked if intent_first else Recorded)
    assert request_row(engine, c).status == ("merged" if intent_first else "cancelled")


def test_unknown_other_head_or_unreadable_is_never_failed(engine, case):
    c = case
    with engine.begin() as conn:
        intend_merge(
            conn,
            project_id=c.p,
            request_id=c.r,
            base_sha=c.trees.base,
            head_sha=c.trees.head,
            receipt=c.receipt,
        )
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.kind == "merge")
            .values(created_at=datetime.now(UTC) - timedelta(seconds=90))
        )
    c.merged, c.pull_head = True, "d" * 40
    assert c.worker() and operation(engine).status == "unknown" and len(c.calls) == 0

    def unreadable():
        raise GitHubFailed("auth_failed")

    c.network_hook = unreadable
    c.now[0] += 61
    assert c.worker() and operation(engine).status == "unknown" and len(c.calls) == 0


def test_ready_has_committed_intent(engine, case):
    c = case
    c.draft = True
    assert c.worker() and len(c.calls) == 1 and len(c.ready_calls) == 1
    with engine.connect() as conn:
        kinds = conn.scalars(select(t.external_operation.c.kind)).all()
    assert sorted(kinds) == ["merge", "pull_request"]


def test_pause_and_resume_after_approval_still_merges(engine, case):
    c = case
    with engine.begin() as conn:
        conn.execute(update(t.request).values(revision=t.request.c.revision + 2))
    assert c.worker() and len(c.calls) == 1
    assert request_row(engine, c).status == "merged"


def test_rate_limit_uses_retry_after(case):
    c = case

    def rate_limited():
        raise GitHubFailed("rate_limited", retry_after=300)

    c.network_hook = rate_limited
    assert c.worker() and len(c.calls) == 0
    c.now[0] += 299
    assert not c.worker()
    c.now[0] += 1
    assert c.worker() and len(c.calls) == 0


def test_unchanged_reasons_do_not_write_again(engine, case):
    c = case
    c.bypass = True
    assert c.worker() and len(c.calls) == 0
    before = request_row(engine, c)
    with engine.connect() as conn:
        count = len(conn.execute(select(t.event)).all())
    c.now[0] += 61
    assert c.worker() and len(c.calls) == 0
    assert request_row(engine, c) == before
    with engine.connect() as conn:
        assert len(conn.execute(select(t.event)).all()) == count


def test_candidate_queries_explain_analyze(engine, case):
    from sqlalchemy import event

    c = case
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        candidates = c.worker.candidates()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(candidates) == 1 and candidates[0].kind == "pull_request" and len(c.calls) == 0
    with engine.connect() as conn:
        version = conn.exec_driver_sql("SHOW server_version").scalar_one()
        for index, (statement, parameters) in enumerate(statements):
            plan = conn.exec_driver_sql(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
            ).scalar_one()[0]
            print(
                f"PostgreSQL {version}; merge candidates {index}: {plan['Plan']['Node Type']}; "
                f"execution {plan['Execution Time']} ms"
            )


def test_worker_dies_after_committed_intent_before_call(engine, case, monkeypatch):
    from aegisflow.orchestration import merge_cycle

    c = case
    original = merge_cycle.perform_merge

    def die(*args, **kwargs):
        assert operation(engine).status == "intended"
        raise SystemExit()

    monkeypatch.setattr(merge_cycle, "perform_merge", die)
    with pytest.raises(SystemExit):
        c.worker()
    assert len(c.calls) == 0
    monkeypatch.setattr(merge_cycle, "perform_merge", original)
    cycle = c.cycle()
    cycle()
    assert len(c.calls) == 0 and operation(engine).status == "unknown"


def test_merge_endpoint_rate_limit_waits(engine, case, monkeypatch):
    c = case

    def limited(*args, **kwargs):
        c.calls.append(1)
        raise GitHubFailed("rate_limited", retry_after=240)

    monkeypatch.setattr(c.github, "squash", limited)
    assert c.worker() and len(c.calls) == 1
    c.now[0] += 239
    assert not c.worker() and len(c.calls) == 1
    assert operation(engine).status == "failed"


def test_receipt_changed_during_observation_does_not_send(engine, case):
    c = case
    once = []

    def change():
        if not once:
            once.append(1)
            with engine.begin() as conn:
                conn.execute(
                    update(t.external_operation)
                    .where(t.external_operation.c.id == "pull")
                    .values(receipt=c.receipt | {"number": 8})
                )

    c.network_hook = change
    assert c.worker() and len(c.calls) == 0


def test_base_branch_changes_after_observation_never_merges(engine, case, monkeypatch):
    c = case
    original = c.github.get_pull

    def changed(remote, number):
        after_observation = bool(c.reads)
        pull = original(remote, number)
        return pull.model_copy(update={"base_ref": "other"}) if after_observation else pull

    monkeypatch.setattr(c.github, "get_pull", changed)
    assert c.worker() and len(c.calls) == 0


def test_repository_wait_is_shared_with_pull_watch(engine, case, monkeypatch):
    from aegisflow.orchestration import worker

    c = case
    attempts = []

    def limited():
        attempts.append(1)
        raise GitHubFailed("rate_limited", retry_after=300)

    c.network_hook = limited
    monkeypatch.setattr(worker, "MergeCycle", lambda *a, **k: c.worker)
    monkeypatch.setattr(worker, "run_repository_operation", lambda *a, **k: False)
    cycle = worker.RepositoryCycle(
        engine, settings=c.settings, data_dir=c.settings.data_dir, clock=lambda: c.now[0]
    )
    cycle.pull_watch.github_for = lambda _: c.github
    cycle.pull_watch.transport_for = lambda _: c.trees.transport
    assert cycle() and len(attempts) == 1 and len(c.calls) == 0
    assert not cycle() and len(attempts) == 1 and len(c.calls) == 0
