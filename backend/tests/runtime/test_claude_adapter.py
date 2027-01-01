"""Adapter chạy qua run_stage với CLI thật và model giả."""

import hashlib
import json
import multiprocessing
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select

from aegisflow.admin.runtime import revoke_account
from aegisflow.api.blobs import BlobStore
from aegisflow.context.outputs import OutputRejected
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables as t
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.recovery import ExpiredLease, recover
from aegisflow.runtime.capacity import acquire_slot
from aegisflow.runtime.cli_adapter import CliAdapter
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.observe import book_usage, runtime_probe
from aegisflow.runtime.process import find
from aegisflow.runtime.submit import OutputBox
from aegisflow.settings import Settings
from tests.orchestration.conftest import *  # noqa: F403
from tests.usage.test_worker_budget import REGISTRY, execute, model_case, reservation  # noqa: F401

from .routed_lab import make_lab, real_binary, session_root  # noqa: F401

PAST = datetime.now(UTC) - timedelta(hours=1)


@pytest.fixture
def lab(make_lab):  # noqa: F811
    return make_lab()


def test_complete_run_is_accepted_and_paid_once(engine, lab):
    lab.stub()
    assert lab.run() == "accepted"
    assert lab.seen.content == "hello"
    calls = [json.loads(line) for line in (lab.root / "requests.jsonl").read_text().splitlines()]
    funds = reservation(engine, lab.case[2])
    assert (funds.status, funds.spent_tokens) == ("settled", 48 * sum(call["main"] for call in calls))
    (row,) = lab.runtime()
    assert row["extinction"] == "confirmed" and row["closed_at"] and row["container_id"]
    assert row["exit_code"] == 0
    assert datetime.now(UTC) - row["container_started_at"] < timedelta(minutes=2)
    assert lab.leftovers() == []
    assert (lab.data / "runtime" / row["container_name"] / "state/tools.spool").stat().st_size > 0


def test_submitted_output_reaches_collect_after_a_rejected_one(lab):
    review = json.dumps({"verdict": "approve", "must_fix": [], "follow_up": []})
    lab.stub(SUBMIT=json.dumps([["review", "{}"], ["review", review]]))
    assert lab.run(outputs=lambda _: OutputBox(frozenset({"review"}))) == "accepted"
    assert lab.seen.box.drafts() == {"review": json.loads(review)}
    with pytest.raises(OutputRejected):  # hộp đã đóng trước khi collect
        lab.seen.box.submit("review", review)
    assert any(path.is_file() for path in (lab.data / "sha256").rglob("*"))  # bản gốc đã che của tool


def test_missing_output_fails_without_collecting(lab):
    lab.stub(SUBMIT=json.dumps([["review", "{}"]]))
    assert lab.run(outputs=lambda _: OutputBox(frozenset({"review"}))) == "failed"
    assert lab.seen.result.error_kind == "artifact_invalid"
    cause = lab.seen.result.cause
    assert cause is not None and (cause.code, cause.items) == ("output_missing", ("review",))
    assert lab.seen.content is None
    assert lab.leftovers() == []


def test_stop_in_turn_two_books_turn_one_and_keeps_the_rest(engine, docker, lab):
    lab.stub(STALL="1")
    stop, outcome = threading.Event(), []
    thread = threading.Thread(target=lambda: outcome.append(lab.run(stop=stop.is_set)))
    thread.start()
    try:
        deadline = time.monotonic() + 40
        while not (lab.root / "turn-two").exists():
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        stop.set()
        started = time.monotonic()
        thread.join(30)
    assert outcome == ["stopped"] and time.monotonic() - started < 15
    funds = reservation(engine, lab.case[2])
    assert (funds.status, funds.spent_tokens) == ("pending", 48)
    assert lab.runtime()[0]["extinction"] == "confirmed"
    assert not docker.owned("container", request=lab.case[1], role="relay")
    assert all(
        not (lab.data / "runtime" / row["container_name"] / "run/run-token").exists() for row in lab.runtime()
    )
    assert lab.leftovers() == []


@pytest.mark.parametrize(("status", "kind"), [("401", "auth"), ("429", "quota")])
def test_provider_refusal_blocks_instead_of_retrying(engine, lab, status, kind):
    lab.stub(STATUS=status)
    assert lab.run() == "failed"
    assert lab.seen.result.error_kind == kind
    request = lab.request()
    assert (request.status, request.blocked_reason) == ("blocked", kind)
    assert lab.leftovers() == []


@pytest.mark.parametrize("gate", ["revoked", "disabled", "binary"])
def test_closed_gate_creates_nothing_and_holds_nothing(engine, docker, lab, gate):
    changes = {}
    if gate == "revoked":
        revoke_account(engine, lab.data, lab.account)
    elif gate == "disabled":
        with engine.begin() as conn:
            conn.execute(t.runtime_profile.update().values(status="disabled"))
    else:
        other = real_binary(lab.root).model_copy(update={"sha256": "0" * 64})
        changes["binary"] = lambda: other
    before = docker.owned("container"), docker.owned("volume")
    assert lab.run(**changes) == "failed"
    assert (docker.owned("container"), docker.owned("volume")) == before
    assert lab.runtime() == [] and lab.seen.attempts == []
    assert lab.request().blocked_reason == "auth"
    funds = reservation(engine, lab.case[2])
    assert (funds.status, funds.spent_tokens) == ("settled", 0)


def test_failed_workspace_frees_everything(engine, docker, lab):
    def broken(stage, grant):
        lab.seen.attempts.append(stage.attempt_id)
        raise RuntimeError("private detail")

    assert lab.run(workspace=broken) == "failed"
    assert lab.runtime()[0]["closed_at"] and lab.leftovers() == []
    assert reservation(engine, lab.case[2]).status == "settled"


def test_waits_for_a_slot_until_stopped(docker, lab):
    path = lab.data / "runtime/slots.lock"
    slots = [
        acquire_slot(docker, path, attempt_id=uuid4().hex, wait_s=0.1, stop=threading.Event())
        for _ in range(3)
    ]
    stop, outcome = threading.Event(), []
    thread = threading.Thread(target=lambda: outcome.append(lab.run(stop=stop.is_set)))
    thread.start()
    try:
        time.sleep(4)
        assert thread.is_alive() and len(docker.owned("container", role="sandbox")) == 3
    finally:
        stop.set()
        thread.join(30)
        for slot in slots:
            slot.release()
    assert outcome == ["stopped"] and lab.leftovers() == []


def test_unusable_output_keeps_the_receipts(engine, lab):
    lab.stub()

    def broken(*_):
        raise RuntimeError("private detail")

    assert lab.run(collect=broken) == "failed"
    funds = reservation(engine, lab.case[2])
    assert funds.status == "settled" and funds.spent_tokens >= 144
    assert lab.leftovers() == []


def test_killed_worker_leaves_its_tokens_to_the_next_one(engine, docker, lab):
    lab.stub(STALL="1")
    worker = multiprocessing.get_context("fork").Process(target=lab.run_and_die)
    worker.start()
    try:
        deadline = time.monotonic() + 40
        while not (lab.root / "turn-two").exists():
            assert worker.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        worker.kill()
        worker.join(5)
    p, r, run, _ = lab.case
    with engine.begin() as conn:
        row = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
        conn.execute(t.attempt.update().where(t.attempt.c.id == row.id).values(lease_expires_at=PAST))
    case = ExpiredLease(
        project_id=p, request_id=r, run_id=run.id, attempt_id=row.id, generation=row.generation
    )
    probe = runtime_probe(engine, docker, data_dir=lab.data, registry=REGISTRY)
    decision = recover(engine, case, probe, registry=REGISTRY, policy=EnginePolicy())
    assert decision.action == "requeued"
    funds = reservation(engine, run)
    assert (funds.status, funds.spent_tokens) == ("pending", 48)
    assert lab.runtime()[0]["extinction"] == "confirmed"
    assert not docker.owned("container", request=lab.case[1], role="relay")
    assert all(
        not (lab.data / "runtime" / row["container_name"] / "run/run-token").exists() for row in lab.runtime()
    )
    book_usage(engine, lab.data, REGISTRY, case)  # đọc lại không cộng hai lần
    assert reservation(engine, run).spent_tokens == 48
    assert docker.owned("container", attempt=row.id) == ()


def test_two_requests_one_worker_dies_on_the_last_line(engine, docker, make_lab):  # noqa: F811
    """Ca xuyên suốt của K06: request kia không bị đụng, request này được dọn và trả đúng một lần."""
    dying, other = make_lab("a"), make_lab("b", text="other")
    dying.stub()
    other.stub(STALL="1")
    worker = multiprocessing.get_context("fork").Process(target=dying.run_and_die)
    worker.start()
    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(other.run()))
    p, r, run, _ = dying.case
    try:
        thread.start()
        deadline = time.monotonic() + 60
        spool = None
        while spool is None or b'"type":"result"' not in spool.read_bytes():
            assert worker.is_alive() and time.monotonic() < deadline
            time.sleep(0.01)
            if spool is None and (rows := dying.runtime()):
                path = dying.data / "runtime" / rows[0]["container_name"] / "state/run.spool"
                spool = path if path.exists() else None
        worker.kill()
        worker.join(5)
        assert reservation(engine, run).status == "held"  # chết trước khi kịp ghi sổ
        while not (other.root / "turn-two").exists():
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)

        with engine.begin() as conn:
            row = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
            conn.execute(t.attempt.update().where(t.attempt.c.id == row.id).values(lease_expires_at=PAST))
        case = ExpiredLease(
            project_id=p, request_id=r, run_id=run.id, attempt_id=row.id, generation=row.generation
        )
        probe = runtime_probe(engine, docker, data_dir=dying.data, registry=REGISTRY)
        decision = recover(engine, case, probe, registry=REGISTRY, policy=EnginePolicy())
        assert decision.action == "requeued"
        calls = [json.loads(line) for line in (dying.root / "requests.jsonl").read_text().splitlines()]
        funds = reservation(engine, run)
        assert (funds.status, funds.spent_tokens) == ("settled", 48 * sum(call["main"] for call in calls))
        assert docker.owned("container", attempt=row.id) == ()
        assert dying.request().status == "planning"

        # Request kia vẫn đang chạy giữa chừng, rồi kết thúc bình thường.
        assert thread.is_alive()
        (attempt,) = other.seen.attempts
        assert len(find(docker, attempt)) == 2
        assert len(docker.owned("container", attempt=attempt, role="relay")) == 1
        assert len(docker.owned("container", attempt=attempt)) == 3
        assert reservation(engine, other.case[2]).status == "held"
        (other.root / "release").touch()
        thread.join(40)
    finally:
        (other.root / "release").touch()
        worker.kill()
        thread.join(40)
    assert outcome == ["accepted"] and other.seen.content == "other"
    assert reservation(engine, other.case[2]).status == "settled"
    assert other.leftovers() == []


def fake_adapter(tmp_path, monkeypatch, run_cli, *, raw=b"", stored=None, account_row=None, **options):
    """CliAdapter không cần Docker: mọi tài nguyên đều giả, chỉ giữ luồng của adapter."""
    from aegisflow.execution.adapter import StageInput
    from aegisflow.runtime import cli_adapter as module
    from aegisflow.runtime.sandbox import Snapshot
    from tests.runtime.conftest import supported_cli_version

    @contextmanager
    def connection():
        yield SimpleNamespace(
            scalar=lambda _: 1,
            execute=lambda _: SimpleNamespace(
                mappings=lambda: SimpleNamespace(
                    one_or_none=lambda: (
                        {"epoch": 1, "max_parallel": 2, "quota_exhausted_at": None, **account_row}
                        if account_row
                        else {
                            "epoch": 1,
                            "max_parallel": 2,
                            "quota_exhausted_at": None,
                            "kind": "api_key",
                            "custom_origin": None,
                            "api_path": None,
                            "auth_style": None,
                        }
                    )
                )
            ),
        )

    engine = SimpleNamespace(begin=connection, connect=connection)
    docker = SimpleNamespace(install_id="fake")
    snapshot = Snapshot(volume="fake", tree_digest="a" * 64)
    sandbox = SimpleNamespace(scratch=None, close=lambda: None)
    guard = SimpleNamespace(start=lambda: None, stop=lambda: None, join=lambda _: None)
    for name, value in {
        "may_spawn": lambda *a, **kw: None,
        "account_lock": lambda *a: True,
        "open_attempt": lambda *a, **kw: None,
        "close_attempt": lambda *a: None,
        "acquire_slot": lambda *a, **kw: SimpleNamespace(start=lambda _: sandbox, release=lambda: None),
        "build_spec": lambda *a, **kw: None,
        "ensure_image": lambda _: "fake",
        "DiskGuard": lambda *a: guard,
        "terminate": lambda *a: SimpleNamespace(extinction="confirmed"),
        "read_run_usage": lambda *a, **kw: None,
        "run_cli": run_cli,
    }.items():
        monkeypatch.setattr(module, name, value)

    def broker(*a, **kw):
        if stored is not None:
            stored.append(kw["store_raw"](raw))
        return SimpleNamespace(offered_tools=(), stop=lambda: None)

    monkeypatch.setattr(module, "Broker", broker)

    @contextmanager
    def network(_):
        yield SimpleNamespace(proxy_url=None, internal="fake")

    data = StageInput(
        project_id="p",
        request_id="r",
        request_key="REQ-1",
        title="Title",
        description=None,
        workflow="flow",
        touches_ui=False,
        touches_backend=False,
        stage_id="stage",
        task_key=None,
        run_id="run",
        attempt_id="attempt",
        generation=1,
        plan_version=1,
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts={},
    )
    adapter = CliAdapter(
        **{
            "driver": driver_for("claude"),
            "engine": cast(Engine, engine),
            "docker": cast(Docker, docker),
            "settings": Settings(database_url="postgresql://unused", data_dir=tmp_path),
            "profile_id": "fake",
            "account_id": "fake",
            "binary": lambda: module.BinaryIdentity(
                path="/fake", sha256="a" * 64, version=supported_cli_version("claude")
            ),
            "prompt": lambda _: "Prompt",
            "workspace": lambda *a: snapshot,
            "collect": lambda *a: None,
            "model": "fake",
            "commands": None,
            "rebind": lambda _: pytest.fail("unexpected_rebind"),
            "allow_write": False,
            "network": network,
            **options,
        }
    )
    account = tmp_path / "runtime/accounts/fake"
    account.mkdir(parents=True)
    (account / "token").write_text("fake")
    return adapter, data


@pytest.mark.parametrize("failure", [None, "run", "collect", "callback"])
def test_raw_output_callback_without_docker(tmp_path, monkeypatch, caplog, failure):
    from aegisflow.context.projection import mask_secrets

    raw = ("sk-" + "x" * 48).encode() + b"\n2 passed\n"
    stored = []

    def run_cli(*a, **kw):
        if failure == "run":
            raise LookupError("private_detail")
        return SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited")

    def collect(*a):
        if failure == "collect":
            raise ArtifactError("invalid_output")

    observed = []

    def on_outputs(data, items):
        observed.append((data.attempt_id, items))
        if failure == "callback":
            raise LookupError("private_callback_detail")

    adapter, data = fake_adapter(
        tmp_path, monkeypatch, run_cli, raw=raw, stored=stored, collect=collect, on_outputs=on_outputs
    )
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    result = adapter.run(data, tmp_path, lambda: False)
    masked = mask_secrets(raw)
    digest = hashlib.sha256(masked).hexdigest()
    assert observed == [(data.attempt_id, ((digest, len(masked)),))]
    assert stored == [digest]
    with BlobStore(tmp_path).open(digest) as content:
        assert content.read() == masked
    expected = {None: None, "callback": None, "run": "crash", "collect": "artifact_invalid"}
    assert result.error_kind == expected[failure]
    assert "private_detail" not in caplog.text and "private_callback_detail" not in caplog.text
    if failure == "callback":
        assert "LookupError" in caplog.text


@pytest.mark.parametrize("kept", [b"patch", None, "error"])
@pytest.mark.parametrize("end", ["quota", "timeout", "stopped"])
def test_interrupted_run_reads_unfinished_work_before_the_volume_goes(
    tmp_path, monkeypatch, caplog, end, kept
):
    order = []

    def run_cli(*a, **kw):
        reason = "exited" if end == "quota" else end
        return SimpleNamespace(extinction="confirmed", exit_code=1, reason=reason, spool_path=tmp_path)

    def unfinished(data, snapshot, kind):
        order.append(("read", snapshot.volume, kind))
        if kept == "error":
            raise LookupError("private_detail")
        return kept

    adapter, data = fake_adapter(
        tmp_path,
        monkeypatch,
        run_cli,
        unfinished=unfinished,
        collect=lambda *a: pytest.fail("collected_an_interrupted_run"),
    )
    from aegisflow.runtime import cli_adapter as module

    monkeypatch.setattr(module, "replay", lambda *a: SimpleNamespace(frames=()))
    from aegisflow.runtime.refusal import Refusal

    monkeypatch.setattr(
        type(adapter.driver), "refusal", lambda *a: Refusal(kind="quota", source="claude_rate_limit")
    )
    monkeypatch.setattr(adapter, "_remove", lambda volume, _: order.append(("removed", volume)))
    result = adapter.run(data, tmp_path, lambda: False)
    kind = {"stopped": "crash"}.get(end, end)
    assert order == [("read", "fake", kind), ("removed", "fake")]
    assert result.error_kind == kind
    assert (result.refusal.kind if result.refusal else None) == ("quota" if end == "quota" else None)
    assert result.unfinished == (kept if kept == b"patch" else None)
    assert "private_detail" not in caplog.text


@pytest.mark.parametrize("case", ["alive", "crash", "finished"])
def test_unfinished_work_is_only_read_after_a_confirmed_interruption(tmp_path, monkeypatch, case):
    def run_cli(*a, **kw):
        return SimpleNamespace(
            extinction="unknown" if case == "alive" else "confirmed",
            exit_code=0 if case == "finished" else None,
            reason={"alive": "timeout", "crash": "docker_failed", "finished": "exited"}[case],
        )

    adapter, data = fake_adapter(
        tmp_path, monkeypatch, run_cli, unfinished=lambda *a: pytest.fail("read_unfinished")
    )
    removed = []
    monkeypatch.setattr(adapter, "_remove", lambda volume, _: removed.append(volume))
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.unfinished is None
    assert removed == ([] if case == "alive" else ["fake"])


@pytest.mark.parametrize("fails", [False, True])
def test_real_quota_leaves_no_volume_with_or_without_unfinished_work(lab, fails):
    lab.stub(STATUS="429")
    volumes = []

    def unfinished(data, snapshot, kind):
        volumes.append(lab.leftovers())
        if fails:
            raise RuntimeError("private detail")
        return b"patch"

    assert lab.run(unfinished=unfinished) == "failed"
    assert len(volumes) == 1 and volumes[0]  # volume vẫn còn khi đọc
    assert lab.seen.result.error_kind == "quota"
    assert lab.seen.result.unfinished == (None if fails else b"patch")
    assert lab.leftovers() == []


def test_busy_account_has_no_provider_refusal(tmp_path, monkeypatch):
    from aegisflow.runtime import cli_adapter as module

    adapter, data = fake_adapter(tmp_path, monkeypatch, lambda *a, **kw: None)
    monkeypatch.setattr(module, "account_lock", lambda *a: False)
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.error_kind == "auth"
    assert result.refusal is None
    assert result.model_called is False


@pytest.mark.parametrize(
    "kind,source,expected",
    [
        ("rate_limit", "claude_429", "quota"),
        ("auth", "claude_auth", "auth"),
        ("model", "claude_model", "crash"),
    ],
)
def test_provider_refusal_reaches_stage_result(tmp_path, monkeypatch, kind, source, expected):
    from aegisflow.runtime import cli_adapter as module
    from aegisflow.runtime.refusal import Refusal

    outcome = SimpleNamespace(extinction="confirmed", exit_code=1, reason="exited", spool_path=tmp_path)
    adapter, data = fake_adapter(tmp_path, monkeypatch, lambda *a, **kw: outcome)
    monkeypatch.setattr(module, "replay", lambda *a: SimpleNamespace(frames=()))
    refusal = Refusal.model_validate({"kind": kind, "source": source})
    monkeypatch.setattr(type(adapter.driver), "refusal", lambda *a: refusal)
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.error_kind == expected
    assert result.refusal == refusal


@pytest.mark.parametrize(
    ("cli", "kind", "file", "expected"),
    [
        ("claude", "setup_token", "token", None),
        ("claude", "api_key", "token", "api_key"),
        ("codex", "api_key", "token", "api_key"),
        ("claude", "chatgpt", "token", None),
        ("codex", "setup_token", "token", None),
        ("codex", "chatgpt", "token", None),
        ("claude", "api_key", "auth.json", None),
        ("codex", "api_key", "auth.json", None),
        ("claude", None, "token", None),
        ("codex", None, "token", "api_key"),
    ],
)
def test_credential_row_and_folder_agree(tmp_path, cli, kind, file, expected):
    from aegisflow.runtime.cli_adapter import credential_for
    from aegisflow.runtime.login import LoginRejected

    (tmp_path / file).write_text("fake-" + uuid4().hex)
    if expected is None:
        with pytest.raises(LoginRejected, match="^login_invalid$"):
            credential_for(tmp_path, cli, kind)
    else:
        assert credential_for(tmp_path, cli, kind) == expected


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_row_file_mismatch_refused_before_container(engine, docker, make_lab, cli):  # noqa: F811
    from aegisflow.contracts.entities import ErrorKind

    from .test_login import payload

    lab = make_lab(cli=cli)
    account = lab.data / "runtime/accounts" / lab.account
    (account / "token").unlink()
    (account / "auth.json").write_bytes(payload())
    with engine.begin() as conn:
        conn.execute(
            t.runtime_account.update().where(t.runtime_account.c.id == lab.account).values(kind="api_key")
        )
    before = docker.owned("container")
    lab.run()
    assert lab.seen.result.error_kind == ErrorKind.AUTH
    assert lab.seen.result.model_called is False
    assert docker.owned("container") == before
    assert lab.runtime() == []


@pytest.mark.parametrize(("stored_style", "wire_style"), [("bearer", "bearer"), ("x_api_key", "x-api-key")])
def test_account_origin_path_and_style_reach_controller(tmp_path, monkeypatch, stored_style, wire_style):
    seen = []

    def run_cli(_docker, session, _broker, **kwargs):
        seen.append(session)
        return SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited")

    row = {
        "kind": "api_key",
        "custom_origin": "https://provider.invalid",
        "api_path": "/gateway/v1",
        "auth_style": stored_style,
    }
    adapter, data = fake_adapter(tmp_path, monkeypatch, run_cli, account_row=row)
    adapter.run(data, tmp_path / "out", lambda: False)
    assert len(seen) == 1
    assert seen[0].credential == "api_key"
    assert seen[0].provider_origin == row["custom_origin"]
    assert seen[0].api_path == row["api_path"]
    assert seen[0].auth_style == wire_style


def test_chatgpt_row_matches_valid_login(tmp_path):
    from aegisflow.runtime.cli_adapter import credential_for

    from .test_login import payload

    (tmp_path / "auth.json").write_bytes(payload())
    assert credential_for(tmp_path, "codex", "chatgpt") == "chatgpt"


def test_relay_close_failure_waits_for_recovery_before_confirmation(engine, docker, lab, monkeypatch):
    from aegisflow.runtime.docker import DockerError
    from aegisflow.runtime.network import RequestNetwork

    close = RequestNetwork.close
    failed = False

    def fail_once(network):
        nonlocal failed
        if network.relay is not None and not failed:
            failed = True
            raise DockerError("docker_failed")
        close(network)

    lab.stub()
    monkeypatch.setattr(RequestNetwork, "close", fail_once)
    lab.run()
    monkeypatch.setattr(RequestNetwork, "close", close)
    p, r, run, _ = lab.case
    (runtime,) = lab.runtime()
    assert failed and runtime["extinction"] == "unknown"
    assert len(docker.owned("container", attempt=runtime["attempt_id"], role="relay")) == 1
    with engine.connect() as conn:
        generation = conn.scalar(
            select(t.attempt.c.generation).where(t.attempt.c.id == runtime["attempt_id"])
        )
    case = ExpiredLease(
        project_id=p, request_id=r, run_id=run.id, attempt_id=runtime["attempt_id"], generation=generation
    )
    observation = runtime_probe(engine, docker, data_dir=lab.data, registry=REGISTRY)(case)
    assert observation.process == "stopped"
    assert docker.owned("container", attempt=runtime["attempt_id"]) == ()
    assert not (lab.data / "runtime" / runtime["container_name"] / "run/run-token").exists()


@pytest.mark.parametrize("classified", [True, False])
def test_empty_complete_usage_requires_classified_refusal(tmp_path, monkeypatch, classified):
    from aegisflow.runtime import cli_adapter as module
    from aegisflow.runtime.refusal import Refusal
    from aegisflow.usage.parser import RunUsage

    outcome = SimpleNamespace(extinction="confirmed", exit_code=1, reason="exited", spool_path=tmp_path)
    adapter, data = fake_adapter(tmp_path, monkeypatch, lambda *a, **kw: outcome)
    monkeypatch.setattr(module, "replay", lambda *a: SimpleNamespace(frames=()))
    monkeypatch.setattr(module, "read_run_usage", lambda *a, **kw: RunUsage(samples=(), complete=True))
    refusal = Refusal(kind="quota", source="claude_rate_limit") if classified else None
    monkeypatch.setattr(type(adapter.driver), "refusal", lambda *a: refusal)
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.usage_complete is classified
    assert result.receipts == ()


@pytest.mark.parametrize("case", ["current", "bad_digest", "wrong_binary", "wrong_version", "wrong_cli"])
def test_code_map_is_offered_only_with_new_certificate(tmp_path, monkeypatch, case):
    from aegisflow.runtime import cli_adapter as module
    from aegisflow.runtime.conformance import CASE_IDS, build_report
    from aegisflow.runtime.output import ToolOutput

    seen = []

    def run_cli(*args, **kwargs):
        return SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited")

    adapter, data = fake_adapter(
        tmp_path,
        monkeypatch,
        run_cli,
        code_map=lambda kind, name, stop: ToolOutput(0, "map", "", False, False),
    )
    adapter.profile_id = "claude-linux"
    from tests.runtime.conftest import supported_cli_version, supported_cli_versions

    version = supported_cli_version("claude")
    other_version = next(item for item in supported_cli_versions("claude") if item != version)
    identity = {"id": "claude-linux", "cli": "claude", "version": version, "binary_sha256": "a" * 64}
    if case == "wrong_binary":
        identity["binary_sha256"] = "b" * 64
    elif case == "wrong_version":
        identity["version"] = other_version
    elif case == "wrong_cli":
        identity["cli"] = "codex"
    report = build_report(
        [{"id": case, "status": "pass"} for case in CASE_IDS],
        available=True,
        profile=identity,
    )
    if case == "bad_digest":
        report["digest"] = "0" * 64
    certified = case == "current"

    def may_spawn(*args, **kwargs):
        kwargs["profile_observer"]({"report": report, "report_digest": report["digest"]})
        return None

    monkeypatch.setattr(module, "may_spawn", may_spawn)

    def broker(*args, **kwargs):
        seen.append(kwargs["code_map"])
        return SimpleNamespace(offered_tools=(), stop=lambda: None, _valid=lambda: True)

    monkeypatch.setattr(module, "Broker", broker)
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.error_kind is None
    assert len(seen) == 1
    assert (seen[0] is not None) == certified
    if certified:
        assert seen[0]("def", "work").stdout == "map"


def test_code_map_running_question_receives_stage_stop(tmp_path, monkeypatch):
    import threading

    from aegisflow.runtime import cli_adapter as module
    from aegisflow.runtime.conformance import CASE_IDS, build_report
    from aegisflow.runtime.output import ToolOutput
    from tests.runtime.conftest import supported_cli_version

    stopped, entered, released = threading.Event(), threading.Event(), threading.Event()

    def ask(kind, name, cancelled):
        entered.set()
        while not cancelled():
            released.wait(0.01)
        released.set()
        return ToolOutput(1, "stopped", "", False, False)

    def run_cli(docker, session, broker, **kwargs):
        worker = threading.Thread(target=lambda: broker.question("def", "work"))
        worker.start()
        assert entered.wait(2)
        stopped.set()
        worker.join(3)
        assert released.is_set() and not worker.is_alive()
        return SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited")

    adapter, data = fake_adapter(tmp_path, monkeypatch, run_cli, code_map=ask)
    adapter.profile_id = "claude-linux"
    report = build_report(
        [{"id": case, "status": "pass"} for case in CASE_IDS],
        available=True,
        profile={
            "id": "claude-linux",
            "cli": "claude",
            "version": supported_cli_version("claude"),
            "binary_sha256": "a" * 64,
        },
    )

    def may_spawn(*args, **kwargs):
        kwargs["profile_observer"]({"report": report, "report_digest": report["digest"]})
        return None

    def broker(*args, **kwargs):
        return SimpleNamespace(
            offered_tools=(), stop=lambda: None, _valid=lambda: True, question=kwargs["code_map"]
        )

    monkeypatch.setattr(module, "may_spawn", may_spawn)
    monkeypatch.setattr(module, "Broker", broker)
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    assert adapter.run(data, tmp_path, stopped.is_set).error_kind is None


@pytest.mark.parametrize("phase", ["workspace", "collect"])
def test_tree_rejection_has_masked_non_crash_cause(tmp_path, monkeypatch, phase):
    from aegisflow.context.projection import mask_secrets
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.runtime.tree import TreeRejected

    path = "src/" + "sk-" + "x" * 48

    def collect(*args):
        raise TreeRejected("link", path)

    adapter, data = fake_adapter(
        tmp_path,
        monkeypatch,
        lambda *a, **k: SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited"),
        collect=collect,
    )
    if phase == "workspace":
        adapter.workspace = collect
    monkeypatch.setattr(adapter, "_remove", lambda *a: None)
    result = adapter.run(data, tmp_path, lambda: False)
    assert result.model_called == (phase == "collect")
    assert result.error_kind == ErrorKind.SANDBOX_VIOLATION
    assert result.cause is not None
    assert result.cause.code == "tree_link"
    assert result.cause.items == (mask_secrets(path.encode()).decode(),)


def test_real_cli_keeps_work_with_environment_links(engine, lab, docker):
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.runtime.workspace import collect_diff

    code = (
        "import os;from pathlib import Path;Path('input.txt').write_text('paid work');"
        "Path('.venv').mkdir();os.symlink('/outside', '.venv/python');"
        "os.symlink('python', '.venv/chain')"
    )
    lab.stub(CALLS=json.dumps([["run_command", {"argv": ["python", "-c", code], "timeout_s": 3}]]))
    works = []

    def collect(stage, snapshot, output, box):
        works.append(collect_diff(docker, snapshot, lab.root / "source", allowed_files=("input.txt",)))
        FakeAdapter(REGISTRY).run(stage, output, lambda: False)

    assert lab.run(allow_write=True, collect=collect) == "accepted"
    assert len(works) == 1
    assert works[0].changed_files == ("input.txt",)
    assert works[0].omitted_files == 2
    assert b"paid work" in works[0].patch
    assert lab.seen.result.error_kind is None
    assert reservation(engine, lab.case[2]).status == "settled"
    assert lab.leftovers() == []
