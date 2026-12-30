"""Nhánh đích đổi giữa các bước kiểm cuối và lần đẩy: request tự theo base mới."""

from uuid import uuid4

import pytest
from sqlalchemy import select, update

import tests.delivery.small_lab as small_lab_module
from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.relay import redeliver
from aegisflow.orchestration.schedule import first_final
from tests.delivery.test_base_follow import cycle, decide, events, gate, push
from tests.delivery.test_worker_death import Crash, die_and_recover
from tests.orchestration.conftest import (
    REGISTRY,
    manager_fix_off,  # noqa: F401
    run_jobs,
)


@pytest.fixture
def lab(small_lab, monkeypatch):
    """Vòng chạy có theo dõi nhánh đích, như worker với GitHub thật."""
    monkeypatch.setattr(
        small_lab_module,
        "run_jobs",
        lambda engine, store, adapter, **options: run_jobs(
            engine, store, adapter, follow_base=True, **options
        ),
    )
    return small_lab


def move_before_push(lab, monkeypatch, *contents, name="unrelated.txt", also=lambda: None):
    """Mỗi lần giao tới GitHub thì đẩy một thay đổi lên nhánh đích, cho đến khi hết `contents`."""
    original, waiting, moved = lab.github.repository, list(contents), []

    def repository(remote):
        if waiting:
            moved.append(push(lab, name, waiting.pop(0)))
            lab.github.intent.base_sha = moved[-1]
            also()
        return original(remote)

    monkeypatch.setattr(lab.github, "repository", repository)
    return moved


def current(lab, request):
    with lab.engine.connect() as conn:
        return conn.execute(select(t.request).where(t.request.c.id == request.id)).one()


def rows(lab, table, request, *conditions):
    with lab.engine.connect() as conn:
        return conn.execute(select(table).where(table.c.request_id == request.id, *conditions)).all()


def event_payloads(lab, kind):
    with lab.engine.connect() as conn:
        return list(
            conn.scalars(
                select(t.event.c.payload)
                .where(t.event.c.project_id == lab.project, t.event.c.type == kind)
                .order_by(t.event.c.stream_seq)
            )
        )


def remote_sha(lab):
    with lab.engine.connect() as conn:
        return conn.scalar(
            select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == lab.repository)
        )


def assert_held(lab, request, *, status="running"):
    row = current(lab, request)
    with lab.engine.connect() as conn:
        steps = request_steps(conn, REGISTRY, row)
    first = first_final(steps, len(REGISTRY.workflows[row.workflow].final.stages))
    assert first is not None
    assert (row.status, row.cursor, row.current_stage_id, row.blocked_reason) == (status, first, None, None)
    finals = rows(lab, t.stage_run, request, t.stage_run.c.step_index >= first)
    done = [run for run in finals if run.status != "skipped"]
    assert done and all(run.reason == "superseded" for run in done)
    assert not [run for run in finals if run.status in ("queued", "running", "waiting_approval")]
    earlier = rows(lab, t.stage_run, request, t.stage_run.c.step_index < first)
    assert all(run.reason != "superseded" for run in earlier if run.plan_version == finals[0].plan_version)
    return row


def assert_delivered(lab, request, base):
    row = current(lab, request)
    assert (row.status, row.base_sha, row.blocked_reason) == ("pr_open", base, None)
    assert len(lab.pushes) == lab.github.creates == len(lab.github.pulls) == 1
    branch = f"refs/heads/aegisflow/{request.key}"
    assert lab.git(lab.remote, "rev-parse", branch) == row.head_sha
    assert lab.git(lab.remote, "rev-parse", branch + "^") == base
    assert not event_payloads(lab, "request.blocked")


def assert_no_retry_used(lab, request):
    assert current(lab, request).extra_attempts == 0
    assert not rows(lab, t.retry_grant, request)


def control(lab, request, action):
    row = current(lab, request)
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request.id}/{action}",
        json={"revision": row.revision},
        headers=lab.signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(row.id, row.revision)},
    )
    assert response.status_code == 200, response.status_code


def test_unrelated_move_is_carried_to_one_pull_request(lab, monkeypatch):
    moved = move_before_push(lab, monkeypatch, "one\n")
    request = lab.run()
    old = assert_held(lab, request)
    assert old.base_sha == lab.base != moved[0] == remote_sha(lab)
    assert not lab.pushes and not lab.github.pulls
    failed = event_payloads(lab, "stage.failed")
    assert [(e["errorKind"], e["action"], e["reason"]) for e in failed] == [
        ("stale_revision", "route", "base_moved_before_push")
    ]
    path = f"/api/v1/projects/{lab.project}/requests/{request.id}"
    assert lab.client.get(path).json()["request"]["waitingForBase"] is True
    assert lab.client.get(path + "/delivery").json()["reason"] is None
    assert_no_retry_used(lab, request)

    assert cycle(lab, [100])()
    lab.resume(request)
    assert_delivered(lab, request, moved[0])
    assert_no_retry_used(lab, request)
    assert [e.payload["outcome"] for e in events(lab, request)] == ["carry"]
    pushes = rows(lab, t.external_operation, request, t.external_operation.c.kind == "push")
    assert {(op.head_sha, op.status) for op in pushes} == {
        (old.head_sha, "failed"),
        (current(lab, request).head_sha, "confirmed"),
    }
    assert [kind for kind, _ in lab.checks if kind != "task"] == ["request", "security"] * 2


def test_new_evidence_comes_only_from_the_new_round(lab, monkeypatch):
    moved = move_before_push(lab, monkeypatch, "one\n")
    request = lab.run()
    before = {row.id for row in rows(lab, t.artifact, request)}
    assert cycle(lab, [100])()
    lab.resume(request)
    evidence = max(
        rows(lab, t.artifact, request, t.artifact.c.kind == "evidence"), key=lambda row: row.created_at
    )
    used = {evidence.content[key] for key in ("verify_id", "security_id", "review_id")}
    assert evidence.content["base_sha"] == moved[0]
    assert not used & before


def test_move_in_an_allowed_file_asks_for_a_new_plan(lab, monkeypatch):
    content = (lab.repo / "src/list-notes.mjs").read_text() + "\n"
    moved = move_before_push(lab, monkeypatch, content, name="src/list-notes.mjs")
    request = lab.run()
    assert_held(lab, request)
    assert cycle(lab, [100])()
    assert [e.payload["outcome"] for e in events(lab, request)] == ["replan"]
    run_jobs(lab.engine, lab.store, lab.adapter, follow_base=True)
    assert decide(lab, request, gate(lab, request, "plan")).status_code == 200
    lab.resume(request)
    assert_delivered(lab, request, moved[0])
    assert_no_retry_used(lab, request)


def test_two_moves_in_a_row(lab, monkeypatch):
    moved = move_before_push(lab, monkeypatch, "one\n", "two\n")
    request = lab.run()
    clock = [100]
    follow = cycle(lab, clock)
    for index in range(2):
        assert len(moved) == index + 1
        assert_held(lab, request)
        assert not lab.pushes
        assert follow()
        lab.resume(request)
        clock[0] += 61
    assert moved[0] != moved[1]
    assert_delivered(lab, request, moved[1])
    assert_no_retry_used(lab, request)


def test_paused_at_that_moment_is_held_after_resume(lab, monkeypatch):
    request = lab.create()
    moved = move_before_push(lab, monkeypatch, "one\n", also=lambda: control(lab, request, "pause"))
    lab.resume(request)
    assert_held(lab, request, status="paused")
    follow = cycle(lab, [100])
    assert not follow()
    control(lab, request, "resume")
    lab.resume(request)
    assert_held(lab, request)
    assert follow()
    lab.resume(request)
    assert_delivered(lab, request, moved[0])
    assert_no_retry_used(lab, request)


def test_worker_dies_after_the_tip_is_stored(lab, monkeypatch):
    moved = move_before_push(lab, monkeypatch, "one\n")
    request = lab.create()
    original, reached = lab.adapter.run, []

    def run(data, output, stop):
        result = original(data, output, stop)
        if result.block_reason == "base_moved_before_push" and not reached:
            reached.append(remote_sha(lab))
            raise Crash()
        return result

    monkeypatch.setattr(lab.adapter, "run", run)
    die_and_recover(lab, request)
    assert reached == moved
    assert_held(lab, request)
    assert cycle(lab, [100])()
    lab.resume(request)
    assert_delivered(lab, request, moved[0])
    # Lượt thử thêm duy nhất là của lần worker chết.
    assert [grant.cause for grant in rows(lab, t.retry_grant, request)] == ["temporary"]


@pytest.mark.usefixtures("manager_fix_off")
def test_without_following_the_request_is_blocked(small_lab, monkeypatch):
    lab = small_lab
    move_before_push(lab, monkeypatch, "one\n")
    request = lab.run()
    row = current(lab, request)
    assert (row.status, row.blocked_reason) == ("blocked", "stale_revision")
    assert [e["reason"] for e in event_payloads(lab, "request.blocked")] == ["stale_revision"]
    assert not lab.pushes and not lab.github.pulls
    assert not rows(lab, t.stage_run, request, t.stage_run.c.reason == "superseded")


@pytest.mark.parametrize("seen_by", ["cycle", "binding"])
def test_base_moves_back_and_the_final_steps_continue(lab, monkeypatch, seen_by):
    move_before_push(lab, monkeypatch, "one\n")
    request = lab.run()
    assert_held(lab, request)
    lab.git(lab.remote, "update-ref", "refs/heads/main", lab.base)
    lab.github.intent.base_sha = lab.base
    follow = cycle(lab, [100])
    if seen_by == "cycle":
        assert follow()
    else:
        with lab.engine.begin() as conn:
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.id == lab.repository)
                .values(remote_sha=lab.base)
            )
        assert not follow()
    assert remote_sha(lab) == lab.base
    assert redeliver(lab.engine, REGISTRY, follow_base=True) == 1
    lab.resume(request)
    assert_delivered(lab, request, lab.base)
    assert_no_retry_used(lab, request)
    assert not events(lab, request)


@pytest.mark.usefixtures("manager_fix_off")
def test_another_stale_head_still_blocks(lab, monkeypatch):
    original, reached = lab.adapter.system_stages.open_pr, []

    def change(engine, **kwargs):
        data = kwargs["stage_input"]
        reached.append(True)
        with engine.begin() as conn:
            conn.execute(
                update(t.request).where(t.request.c.id == data.request_id).values(head_sha=data.base_sha)
            )
        return original(engine, **kwargs)

    monkeypatch.setattr(lab.adapter.system_stages, "open_pr", change)
    request = lab.run()
    row = current(lab, request)
    assert reached == [True]
    assert (row.status, row.blocked_reason) == ("blocked", "stale_revision")
    assert remote_sha(lab) == lab.base and not lab.pushes
    assert not rows(lab, t.stage_run, request, t.stage_run.c.reason == "superseded")
