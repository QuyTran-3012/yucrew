from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, insert, select

from aegisflow.db import tables as t
from aegisflow.runtime import accounts
from aegisflow.runtime.account_cycle import AccountCycle
from tests.api.conftest import *  # noqa: F403


def test_cycle_expires_draft(engine, db, tmp_path):
    cycle = AccountCycle(engine, tmp_path)
    cycle()
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        accounts.create_draft(
            conn,
            owner,
            accounts.AccountForm(provider="openai", kind="api_key", label="Test"),
            "fake-" + uuid4().hex,
            now=conn.scalar(select(func.clock_timestamp())) - timedelta(minutes=11),
        )
    assert cycle()
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_account_draft.c.state)) == "expired"


def test_box_retry_and_log_once(engine, db, tmp_path, monkeypatch, caplog):
    from aegisflow.runtime import account_cycle
    from aegisflow.runtime.sealed_box import BoxError

    original = account_cycle.WorkerBox
    calls = []

    def box(*args):
        calls.append(1)
        if len(calls) <= 3:
            raise BoxError()
        return original(*args)

    monkeypatch.setattr(account_cycle, "WorkerBox", box)
    cycle = AccountCycle(engine, tmp_path)
    for _ in range(4):
        cycle()
    assert len(calls) == 4
    assert caplog.text.count("account_box_unavailable") == 1
    assert cycle.box is not None


def test_cycle_sweeps_revoked_once(engine, db, tmp_path):
    from aegisflow.admin.runtime import add_account

    identity = add_account(engine, tmp_path, "anthropic", "A", lambda: "fake-" + uuid4().hex)
    with engine.begin() as conn:
        accounts.revoke_row(conn, identity, 1)
    cycle = AccountCycle(engine, tmp_path)
    assert cycle()
    assert not (tmp_path / "runtime/accounts" / identity / "token").exists()
    assert not cycle()


def test_check_then_save_cycle(engine, db, tmp_path, monkeypatch):
    import socket

    from aegisflow.runtime import account_check
    from tests.runtime.test_account_check import provider

    secret = "fake-" + uuid4().hex
    cycle = AccountCycle(engine, tmp_path)
    cycle()
    with provider(tmp_path, "ok", secret) as (server, trust, seen):
        with engine.begin() as conn:
            owner = uuid4().hex
            conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
            item = accounts.create_draft(
                conn,
                owner,
                accounts.AccountForm(
                    provider="openai",
                    kind="api_key",
                    label="Test",
                    models=("small", "large"),
                    custom_origin=f"https://provider.test:{server.server_port}",
                    api_path="/v1",
                ),
                secret,
            )
        run_check = account_check.run_check
        monkeypatch.setattr(
            account_check,
            "run_check",
            lambda *args, **kwargs: run_check(
                *args,
                **kwargs,
                trust=trust,
                resolver=lambda *_a, **_k: socket.getaddrinfo(
                    "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
                ),
            ),
        )
        assert cycle()
        with engine.begin() as conn:
            checked = accounts.read_draft(conn, owner, item["id"])
            assert checked["state"] == "checked"
            accounts.save_draft(conn, owner, item["id"], checked["revision"], checked["fingerprint"])
        assert cycle()
        assert len(seen) == 3
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_account)).mappings().one()
        assert row["status"] == "active"
        assert conn.scalar(select(t.runtime_account_draft.c.credential_ciphertext)) is None
    assert (tmp_path / "runtime/accounts" / row["id"] / "token").stat().st_mode & 0o777 == 0o600


def test_failed_save_does_not_block_check(engine, db, tmp_path, monkeypatch):
    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import draft, intend, passed

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    intend(engine, owner, passed(engine, box, owner))
    item = draft(engine, box, owner)
    monkeypatch.setattr(accounts, "process_save", lambda *_: (_ for _ in ()).throw(OSError()))
    calls = []
    monkeypatch.setattr(
        account_check, "run_check", lambda _e, _b, identity, _w, **kwargs: calls.append(identity) or True
    )
    assert AccountCycle(engine, tmp_path)()
    assert calls == [item["id"]]


def test_expired_check_lease_is_reclaimed(engine, db, tmp_path, monkeypatch):
    from sqlalchemy import update

    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import draft

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    item = draft(engine, box, owner)
    with engine.begin() as conn:
        accounts.claim_draft(conn, item["id"], "old")
        conn.execute(
            update(t.runtime_account_draft)
            .where(t.runtime_account_draft.c.id == item["id"])
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    calls = []
    monkeypatch.setattr(
        account_check, "run_check", lambda _e, _b, identity, _w, **kwargs: calls.append(identity) or True
    )
    assert AccountCycle(engine, tmp_path)()
    assert calls == [item["id"]]


def test_parallel_cycles_claim_once(engine, db, tmp_path, monkeypatch):
    import concurrent.futures
    import threading

    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import draft, intend, passed

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    item = draft(engine, box, owner)
    calls = []

    def check(engine, box, identity, worker, **kwargs):
        with engine.begin() as conn:
            claim = accounts.claim_draft(conn, identity, worker)
        if claim is None:
            return False
        calls.append(identity)
        with engine.begin() as conn:
            return accounts.finish_check(conn, claim, worker, "ok", {"lines": [], "models": []})

    monkeypatch.setattr(account_check, "run_check", check)
    cycles = [AccountCycle(engine, tmp_path), AccountCycle(engine, tmp_path)]
    barrier = threading.Barrier(2, timeout=5)

    def run(cycle):
        barrier.wait()
        return cycle()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, cycles))
    assert calls == [item["id"]]
    intent = intend(engine, owner, passed(engine, box, owner))
    barrier.reset()
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, cycles))
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.runtime_account)) == 1
        assert (
            conn.scalar(
                select(t.runtime_account_save_intent.c.state).where(
                    t.runtime_account_save_intent.c.id == intent
                )
            )
            == "confirmed"
        )


def test_wrong_box_key_retries_and_sweeps(engine, db, tmp_path, monkeypatch, caplog):
    from sqlalchemy import update

    from aegisflow.admin.runtime import add_account
    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import draft

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    item = draft(engine, box, owner)
    identity = add_account(engine, tmp_path, "anthropic", "A", lambda: "fake-" + uuid4().hex)
    with engine.begin() as conn:
        accounts.revoke_row(conn, identity, 1)
        conn.execute(update(t.runtime_box_key).values(public_key=bytes(32)))
    calls = []
    monkeypatch.setattr(
        account_check, "run_check", lambda _e, _b, identity, _w, **kwargs: calls.append(identity) or True
    )
    cycle = AccountCycle(engine, tmp_path)
    assert cycle()
    assert not cycle()
    assert not cycle()
    assert not calls
    assert caplog.text.count("account_box_unavailable") == 1
    assert not (tmp_path / "runtime/accounts" / identity / "token").exists()
    with engine.begin() as conn:
        conn.execute(update(t.runtime_box_key).values(public_key=box.public_key))
    assert cycle()
    assert calls == [item["id"]]


def test_check_sweep_runs_at_most_once_a_minute(engine, db, tmp_path, monkeypatch):
    from aegisflow.runtime import account_cycle

    clock = [100.0]
    calls = []
    monkeypatch.setattr(account_cycle, "monotonic", lambda: clock[0])
    monkeypatch.setattr(account_cycle, "sweep_checks", lambda *args: calls.append(clock[0]))
    cycle = AccountCycle(engine, tmp_path, docker=object())
    cycle()
    cycle()
    clock[0] += 59
    cycle()
    clock[0] += 1
    cycle()
    assert calls == [100.0, 160.0]


def test_stop_is_passed_to_running_check(engine, db, tmp_path, monkeypatch):
    from threading import Event

    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import draft

    cycle_stop = Event()
    cycle = AccountCycle(engine, tmp_path, docker=object(), stop=cycle_stop)
    cycle.box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    draft(engine, cycle.box, owner)
    seen = []

    def run(*args, **kwargs):
        cycle_stop.set()
        seen.append(kwargs["stop"].is_set())
        return True

    monkeypatch.setattr(account_check, "run_check", run)
    monkeypatch.setattr("aegisflow.runtime.account_cycle.sweep_checks", lambda *args: None)
    assert cycle()
    assert seen == [True]


def test_two_cycles_finish_one_models_draft(engine, db, tmp_path, monkeypatch):
    import concurrent.futures
    import threading

    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import form, intend, passed

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    intent = intend(engine, owner, passed(engine, box, owner))
    accounts.process_save(engine, tmp_path, box, intent)
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        draft = accounts.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
    calls = []

    def fake_list(_form, _secret, result, **_kwargs):
        calls.append(1)
        result["models"] = [
            {"model": "small", "status": "not_checked"},
            {"model": "large", "status": "not_checked"},
        ]

    monkeypatch.setattr(account_check, "_list_api", fake_list)
    cycles = [AccountCycle(engine, tmp_path), AccountCycle(engine, tmp_path)]
    barrier = threading.Barrier(2, timeout=5)

    def run(cycle):
        barrier.wait()
        return cycle()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, cycles))
    with engine.connect() as conn:
        result = accounts.read_draft(conn, owner, draft["id"])
        assert result["result_code"] == "ok"
        assert result["state"] == "checked"
    assert calls == [1]


def test_cycle_uses_resolved_github_mode_not_process_environment(engine, db, tmp_path, monkeypatch):
    from aegisflow.runtime import account_cycle

    seen = []
    monkeypatch.setattr(account_cycle.accounts, "sweep_revoked", lambda *_: False)
    monkeypatch.setattr(account_cycle.github_token, "expire", lambda *_: False)
    monkeypatch.setattr(
        account_cycle.github_token,
        "cycle",
        lambda *args, **kwargs: seen.append(kwargs["mode"]) or True,
    )
    monkeypatch.setenv("YUCREW_GITHUB", "simulated")
    cycle = AccountCycle(engine, tmp_path, github_mode="real")
    from aegisflow.runtime.sealed_box import WorkerBox

    cycle.box = WorkerBox(engine, tmp_path)
    assert cycle()
    assert seen == ["real"]
