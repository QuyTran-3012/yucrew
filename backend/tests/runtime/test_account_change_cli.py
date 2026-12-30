"""Kiểm tra đổi tài khoản Claude bằng CLI thật."""

import json
import threading

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.contracts.artifacts import UNFINISHED_DIFF
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.conftest import REGISTRY
from tests.runtime.routed_lab import Selective, drive, make_lab, prepare_routed, session_root  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401


class ContainerSampler:
    def __init__(self, docker):
        self.docker = docker
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._sample, daemon=True)
        self.seen: set[str] = set()
        self.overlap = False
        self.error: Exception | None = None

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(10)
        assert not self.thread.is_alive()

    def _sample(self):
        # Một lệnh `docker ps` cho mỗi mẫu: container có thể biến mất giữa hai lệnh.
        while not self.stop.is_set():
            try:
                listed = self.docker.run(
                    "ps",
                    "--filter",
                    f"label=aegisflow.install={self.docker.install_id}",
                    "--format",
                    '{{.Label "aegisflow.role"}} {{.Label "aegisflow.attempt"}}',
                ).stdout.decode()
            except Exception as error:
                self.error = error
                return
            rows = [line.split() for line in listed.splitlines()]
            attempts = {row[1] for row in rows if len(row) == 2 and row[0] in ("controller", "sandbox")}
            self.seen |= attempts
            self.overlap |= len(attempts) > 1
            self.stop.wait(0.01)


def _requests(root):
    path = root / "requests.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _cleanup(docker, context, models):
    for model in models:
        docker.run("rm", "-f", model, check=False)
    docker.run("network", "rm", context.lab.network_name, check=False)


def _assert_clean(docker, context):
    assert docker.owned("container") == ()
    assert docker.owned("volume") == ()
    assert docker.owned("network") == ()
    for lab in (context.lab, context.second_lab):
        assert not list((lab.data / "runtime").rglob("login.run"))
        assert not list((lab.data / "runtime").rglob("home/codex/auth.json"))


def _approve_plan(client, signed_in, engine, project, request):
    with engine.connect() as conn:
        gate = conn.execute(
            select(t.gate)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.gate.c.project_id)
                & (t.stage_run.c.id == t.gate.c.gate_run_id),
            )
            .where(
                t.gate.c.project_id == project,
                t.gate.c.request_id == request.id,
                t.gate.c.closed_at.is_(None),
                t.stage_run.c.status == "waiting_approval",
            )
        ).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": gate.kind,
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {
            "Idempotency-Key": request.id + "approve",
            "If-Match": etag_of(gate.gate_run_id, gate.revision),
        },
    )
    assert response.status_code == 200
    relay(engine, REGISTRY)


def _gate_run():
    return next(
        stage_id
        for stage_id in REGISTRY.workflows["small-change"].planning
        if REGISTRY.stages[stage_id].kind == "gate"
    )


def _adapter(context):
    class NoUsage:
        def run(self, stage_input, output_dir, stop):
            result = context.fake.run(stage_input, output_dir, stop)
            return result.model_copy(update={"model_called": False, "receipts": ()})

    return Selective(context.routed, NoUsage(), context.stage_ids)


def _start(client, signed_in, engine, context):
    """Đưa request tới lượt viết code đang chờ trong hàng đợi."""
    request, _ = drive(
        client,
        signed_in,
        engine,
        context.store,
        context.project,
        lambda row: row.stage_id == _gate_run() and row.status == "waiting_approval",
        _adapter(context),
    )
    _approve_plan(client, signed_in, engine, context.project, request)
    with engine.connect() as conn:
        return conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id, t.stage_run.c.stage_id.in_(context.stage_ids)
            )
        ).one()


def _attempt_once(engine, context, run):
    with engine.begin() as conn:  # bỏ hẹn giờ của lần thử lại
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(not_before=None))
    outcome = run_stage(
        engine,
        context.store,
        _adapter(context),
        REGISTRY,
        _policy(),
        context.project,
        run.id,
        "test-worker",
    )
    with engine.connect() as conn:
        errors = conn.scalars(
            select(t.attempt.c.error_kind)
            .where(t.attempt.c.stage_run_id == run.id)
            .order_by(t.attempt.c.generation)
        ).all()
    return outcome, errors


def _policy():
    model = "claude-sonnet-4-6"
    return EnginePolicy(
        select_accounts=True, model_defaults=tuple(("claude", tier, model) for tier in ("cheap", "strong"))
    )


def _accounts(engine, context):
    first, second = context.lab, context.second_lab
    assert bool(
        (first.data / "runtime/accounts" / first.account / "token").read_bytes()
        != (second.data / "runtime/accounts" / second.account / "token").read_bytes()
    )
    with engine.begin() as conn:
        for position, lab in enumerate((first, second)):
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == lab.account)
                .values(position=position)
            )


def _authorized(lab):
    return [json.loads(line)["authorized"] for line in (lab.root / "endpoint.jsonl").read_text().splitlines()]


def _attempts(engine, run):
    with engine.connect() as conn:
        attempts = conn.execute(
            select(t.attempt).where(t.attempt.c.stage_run_id == run.id).order_by(t.attempt.c.generation)
        ).all()
        runtime = conn.execute(
            select(t.runtime_attempt).where(t.runtime_attempt.c.attempt_id.in_([row.id for row in attempts]))
        ).all()
    return attempts, runtime


def _assert_routes(context, attempts, runtime):
    assert [(row.generation, row.cli) for row in attempts] == [(1, "claude"), (2, "claude")]
    assert {row.attempt_id: row.account_id for row in runtime} == {
        attempts[0].id: context.lab.account,
        attempts[1].id: context.second_lab.account,
    }


@pytest.mark.parametrize("edited", ["claude-only.txt", "README.md"], ids=["out_of_scope", "in_scope"])
def test_real_cli_account_change_uses_fresh_workspace(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
    edited,
):
    context = prepare_routed(
        member_project,
        bind_repository,
        engine,
        session_root,
        monkeypatch,
        docker,
        make_lab,
        second_claude=True,
    )
    _accounts(engine, context)
    handoff = json.dumps({"decisions": [], "open_questions": [], "tests_added": []})
    first = context.lab.stub(
        CALLS=json.dumps([["write_file", {"path": edited, "content": "first\n"}]]), STATUS_AFTER_TOOL="429"
    )
    models = [first]
    sampler = ContainerSampler(docker)
    sampler.start()
    try:
        run = _start(client, signed_in, engine, context)
        assert _attempt_once(engine, context, run) == ("failed", ["quota"])
        first_requests = _authorized(context.lab)
        docker.run("rm", "-f", first)
        second = context.second_lab.stub(
            CALLS=json.dumps(
                [
                    ["read_file", {"path": edited}],
                    ["write_file", {"path": "README.md", "content": "second\n"}],
                    ["submit_output", {"name": "handoff", "content": handoff}],
                ]
            )
        )
        models.append(second)
        context.lab.test_endpoint = context.second_lab.test_endpoint
        assert _attempt_once(engine, context, run) == ("accepted", ["quota", None])
    finally:
        sampler.close()
        _cleanup(docker, context, models)
    assert sampler.error is None and not sampler.overlap
    assert first_requests and all(first_requests)
    second_requests = _authorized(context.second_lab)
    assert second_requests and all(second_requests)
    assert _authorized(context.lab) == first_requests
    attempts, runtime = _attempts(engine, run)
    _assert_routes(context, attempts, runtime)
    assert {row.id for row in attempts} <= sampler.seen
    with engine.connect() as conn:
        grants = conn.execute(select(t.retry_grant).where(t.retry_grant.c.stage_run_id == run.id)).all()
        reservations = conn.execute(
            select(t.reservation)
            .join(
                t.attempt,
                (t.attempt.c.project_id == t.reservation.c.project_id)
                & (t.attempt.c.id == t.reservation.c.attempt_id),
            )
            .where(t.attempt.c.stage_run_id == run.id)
            .order_by(t.attempt.c.generation)
        ).all()
        artifact = conn.execute(
            select(t.artifact).where(t.artifact.c.attempt_id == attempts[-1].id, t.artifact.c.kind == "diff")
        ).one()
        unfinished = conn.execute(
            select(t.artifact).where(
                t.artifact.c.request_id == run.request_id, t.artifact.c.kind == UNFINISHED_DIFF
            )
        ).all()
    assert len(grants) == 1 and grants[0].cause == "quota"
    assert [(row.status, row.spent_tokens) for row in reservations] == [("pending", 48), ("settled", 192)]
    with context.store.open(artifact.blob_sha256) as handle:
        diff = handle.read()
    assert b"README.md" in diff and b"claude-only.txt" not in diff
    assert b"first" not in diff and b"+second" in diff and b"-old" in diff
    if edited == "README.md":
        (row,) = unfinished
        assert row.attempt_id == attempts[0].id
        assert row.id in attempts[1].input_artifact_ids
        assert row.id not in attempts[0].output_artifact_ids
        with context.store.open(row.blob_sha256) as handle:
            half = handle.read()
        assert b"-old" in half and b"+first" in half and b"second" not in half
    else:
        assert unfinished == []
    _assert_clean(docker, context)


def test_real_cli_all_accounts_refused_waits(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
):
    context = prepare_routed(
        member_project,
        bind_repository,
        engine,
        session_root,
        monkeypatch,
        docker,
        make_lab,
        second_claude=True,
    )
    _accounts(engine, context)
    first = context.lab.stub(CALLS="[]", STATUS="429")
    models = [first]
    try:
        run = _start(client, signed_in, engine, context)
        assert _attempt_once(engine, context, run) == ("failed", ["quota"])
        docker.run("rm", "-f", first)
        second = context.second_lab.stub(CALLS="[]", STATUS="429")
        models.append(second)
        context.lab.test_endpoint = context.second_lab.test_endpoint
        assert _attempt_once(engine, context, run) == ("failed", ["quota", "quota"])
        before = len(_requests(context.second_lab.root))
        outcome, errors = _attempt_once(engine, context, run)
        assert outcome in ("quota", "busy") and errors == ["quota", "quota"]
        assert len(_requests(context.second_lab.root)) == before
    finally:
        _cleanup(docker, context, models)
    attempts, runtime = _attempts(engine, run)
    _assert_routes(context, attempts, runtime)
    with engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == run.request_id)).one()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run.id)).one()
    assert request.status != "blocked"
    assert stage.status == "queued" and stage.reason in ("quota", "busy")
    assert _authorized(context.lab) and all(_authorized(context.lab))
    assert _authorized(context.second_lab) and all(_authorized(context.second_lab))
    _assert_clean(docker, context)


def test_claude_pinned_second_account_only(engine, db, make_lab, docker):  # noqa: F811
    first = make_lab("pinned-first")
    second = make_lab("pinned-second")
    model = "claude-sonnet-4-6"
    assert bool(
        (first.data / "runtime/accounts" / first.account / "token").read_bytes()
        != (second.data / "runtime/accounts" / second.account / "token").read_bytes()
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account).where(t.runtime_account.c.id == first.account).values(position=1)
        )
        conn.execute(
            update(t.runtime_account).where(t.runtime_account.c.id == second.account).values(position=0)
        )
        for identity in (first.account, second.account):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=identity,
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=func.clock_timestamp(),
                )
            )
    policy = EnginePolicy(
        select_accounts=True, model_defaults=tuple(("claude", tier, model) for tier in ("cheap", "strong"))
    )
    stub = second.stub()
    try:
        # FakeAdapter hoàn tất output của registry; CLI thật chỉ đọc workspace.
        assert (
            second.run(execution_policy=policy, account_id=first.account, model="other-model") == "accepted"
        )
        assert second.seen.result.model_called
        runtime = second.runtime()
        assert len(runtime) == 1 and runtime[0]["account_id"] == second.account
        assert runtime[0]["route_reason"] is not None
        endpoint = [json.loads(line) for line in (second.root / "endpoint.jsonl").read_text().splitlines()]
        assert endpoint and all(row["authorized"] for row in endpoint)
        assert second.leftovers() == []
    finally:
        docker.run("rm", "-f", stub, check=False)
        for lab in (first, second):
            docker.run("network", "rm", lab.network_name, check=False)
