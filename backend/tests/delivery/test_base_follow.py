from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.base_cycle import BaseCycle


def cycle(lab, clock):
    clones = lab.root / "clones"
    clones.mkdir(exist_ok=True)
    target = clones / lab.repository
    if not target.exists():
        target.symlink_to(lab.clone, target_is_directory=True)
    return BaseCycle(
        lab.engine,
        lab.settings,
        data_dir=lab.root,
        clock=lambda: clock[0],
        github_for=lambda _: lab.github,
        transport_for=lambda _: lab.transport,
    )


def push(lab, name, content):
    work = lab.root / "other"
    if not work.exists():
        lab.git(lab.root, "clone", str(lab.remote), str(work))
        lab.git(work, "config", "user.name", "Test")
        lab.git(work, "config", "user.email", "test@example.invalid")
    path = work / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    lab.git(work, "add", name)
    lab.git(work, "commit", "-m", "Change base")
    lab.git(work, "push", "origin", "HEAD:main")
    return lab.git(work, "rev-parse", "HEAD")


def gate(lab, request, kind):
    with lab.engine.connect() as conn:
        return conn.execute(
            select(t.gate).where(
                t.gate.c.request_id == request.id,
                t.gate.c.kind == kind,
                t.gate.c.closed_at.is_(None),
            )
        ).one()


def decide(lab, request, old):
    return lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request.id}/approvals",
        json={
            "gateRunId": old.gate_run_id,
            "gate": old.kind,
            "revision": old.revision,
            "digest": old.digest,
            "decision": "approve",
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(old.gate_run_id, old.revision)},
    )


def events(lab, request):
    with lab.engine.connect() as conn:
        return conn.execute(
            select(t.event).where(
                t.event.c.project_id == lab.project,
                t.event.c.type == "request.base_changed",
            )
        ).all()


def test_carry_runs_final_again(small_lab):
    lab = small_lab
    request = lab.run()
    old = gate(lab, request, "pr")
    branch = lab.github.intent.branch
    before = len(lab.checks)
    new = push(lab, "unrelated.txt", "unrelated\n")
    assert cycle(lab, [100])()
    with lab.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.approval_carryover)) == 1
        assert conn.scalar(
            select(t.approval.c.active).where(
                t.approval.c.request_id == request.id, t.approval.c.gate == "plan"
            )
        )
        assert conn.scalar(select(t.gate.c.closed_at).where(t.gate.c.gate_run_id == old.gate_run_id))
    assert decide(lab, request, old).status_code != 200
    lab.github.intent.base_sha = new
    request = lab.resume(request)
    assert request.status == "pr_open" and request.base_sha == new
    assert [kind for kind, _ in lab.checks[before:]] == ["request", "security"]
    assert gate(lab, request, "pr").gate_run_id != old.gate_run_id
    assert len(lab.github.pulls) == 1 and lab.github.pulls[0].number == 1
    assert lab.github.intent.branch == branch


def test_replan_after_allowed_file_changes(small_lab):
    lab = small_lab
    request = lab.run()
    new = push(lab, "src/list-notes.mjs", (lab.repo / "src/list-notes.mjs").read_text() + "\n")
    assert cycle(lab, [100])()
    from tests.orchestration.conftest import run_jobs

    run_jobs(lab.engine, lab.store, lab.adapter)
    plan = gate(lab, request, "plan")
    assert decide(lab, request, plan).status_code == 200
    lab.github.intent.base_sha = new
    request = lab.resume(request)
    assert request.status == "pr_open" and request.base_sha == new
    assert len(lab.github.pulls) == 1


def test_move_after_fetch_is_seen_next_round(small_lab, monkeypatch):
    lab = small_lab
    request = lab.run()
    first = push(lab, "unrelated.txt", "one\n")
    fetch = lab.transport.fetch
    newer = []

    def moving(*args, **kwargs):
        result = fetch(*args, **kwargs)
        if not newer:
            newer.append(push(lab, "unrelated.txt", "two\n"))
        return result

    monkeypatch.setattr(lab.transport, "fetch", moving)
    clock = [100]
    follow = cycle(lab, clock)
    assert follow()
    with lab.engine.connect() as conn:
        assert conn.scalar(select(t.request.c.base_sha).where(t.request.c.id == request.id)) == first
    clock[0] += 61
    assert follow()
    with lab.engine.connect() as conn:
        assert conn.scalar(select(t.request.c.base_sha).where(t.request.c.id == request.id)) == newer[0]
    assert len(events(lab, request)) == 2


def test_two_cycles_apply_once(small_lab):
    lab = small_lab
    request = lab.run()
    push(lab, "unrelated.txt", "one\n")
    follows = [cycle(lab, [100]), cycle(lab, [100])]
    barrier = Barrier(2, timeout=30)

    def run(index):
        follow = follows[index]
        barrier.wait()
        return follow()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert any(results)
    assert len(events(lab, request)) == 1
    with lab.engine.connect() as conn:
        queued = conn.scalar(
            select(func.count())
            .select_from(t.stage_run)
            .where(t.stage_run.c.request_id == request.id, t.stage_run.c.status == "queued")
        )
    assert queued == 1


@pytest.mark.parametrize("first", ["decision", "base"])
def test_decision_and_base_change_are_serialized(small_lab, first, app):
    from threading import Event
    from time import monotonic, sleep

    from sqlalchemy import text

    lab = small_lab
    request = lab.run()
    old = gate(lab, request, "pr")
    app.state.settings = app.state.settings.model_copy(update={"github": "real", "merge": "on"})
    with lab.engine.begin() as conn:
        conn.execute(t.audit_log.insert().values(action="backup.rehearsed", detail={}))
        for code in ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch"):
            conn.execute(
                t.pr_check.insert().values(
                    project_id=lab.project,
                    id=uuid4().hex,
                    request_id=request.id,
                    head_sha=request.head_sha,
                    code=code,
                    passed=True,
                )
            )
    from aegisflow.api.decisions import approval_blockers

    with lab.engine.connect() as conn:
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert approval_blockers(conn, current, old, app.state.settings) == ()
    new = push(lab, "unrelated.txt", "one\n")
    follow = cycle(lab, [100])
    ready = Barrier(3, timeout=30)
    starts = {"decision": Event(), "base": Event()}

    def run(kind):
        ready.wait()
        assert starts[kind].wait(30)
        return decide(lab, request, old).status_code if kind == "decision" else follow()

    def wait_blocked(count):
        deadline = monotonic() + 30
        while monotonic() < deadline:
            with lab.engine.connect() as conn:
                blocked = conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND cardinality(pg_blocking_pids(pid)) > 0"
                    )
                )
            if blocked >= count:
                return
            sleep(0.05)
        raise AssertionError("lock_wait_timeout")

    other = "base" if first == "decision" else "decision"
    with lab.engine.connect() as holder:
        transaction = holder.begin()
        holder.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        with ThreadPoolExecutor(max_workers=2) as pool:
            decision = pool.submit(run, "decision")
            base = pool.submit(run, "base")
            ready.wait()
            starts[first].set()
            wait_blocked(1)
            starts[other].set()
            wait_blocked(2)
            transaction.commit()
            status = decision.result(timeout=30)
            assert base.result(timeout=30)
    with lab.engine.connect() as conn:
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        active = conn.execute(
            select(t.approval).where(
                t.approval.c.request_id == request.id,
                t.approval.c.gate == "pr",
                t.approval.c.active,
            )
        ).all()
    # Duyệt trước vẫn được nhận, nhưng hết hiệu lực khi nhánh đích đổi trước lúc hợp nhất.
    assert (status == 200) == (first == "decision")
    assert current.base_sha == new and active == []
