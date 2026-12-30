import concurrent.futures
import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.runtime import accounts as a
from aegisflow.runtime.gates import account_lock
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.conftest import *  # noqa: F403
from tests.orchestration.conftest import run_seed  # noqa: F401


@pytest.fixture
def owner(engine, db):
    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=identity, kind="owner", name="Owner"))
    return identity


def form(**over):
    return a.AccountForm(
        provider="anthropic", kind="api_key", label="Test", models=("small", "large"), **over
    )


def draft(engine, box, owner, **over):
    with engine.begin() as conn:
        return a.create_draft(conn, owner, form(), "fake-" + uuid4().hex, **over)


def passed(engine, box, owner, **over):
    item = draft(engine, box, owner, **over)
    with engine.begin() as conn:
        claim = a.claim_draft(conn, item["id"], "worker")
    with engine.begin() as conn:
        a.finish_check(
            conn,
            claim,
            "worker",
            "ok",
            {
                "lines": ["address", "key"],
                "models": [
                    {"model": "small", "status": "available"},
                    {"model": "large", "status": "available"},
                ],
            },
        )
        return a.read_draft(conn, owner, item["id"])


def intend(engine, owner, item):
    with engine.begin() as conn:
        return a.save_draft(conn, owner, item["id"], item["revision"], item["fingerprint"])


@pytest.mark.parametrize(
    "point", ("intent", "temporary", "fsync", "rename", "directory", "file_written", "confirmed")
)
def test_save_crash_reconcile_twice(engine, db, tmp_path, owner, point):
    box = WorkerBox(engine, tmp_path)
    item = passed(engine, box, owner)
    intent = intend(engine, owner, item)

    def crash(at):
        if at == point:
            raise RuntimeError("crash")

    if point != "intent":
        with pytest.raises(RuntimeError, match="crash"):
            a.process_save(engine, tmp_path, box, intent, checkpoint=crash)
    a.reconcile_saves(engine, tmp_path, box)
    a.reconcile_saves(engine, tmp_path, box)
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_account)).mappings().one()
        assert conn.scalar(select(t.runtime_account_draft.c.credential_ciphertext)) is None
        assert conn.scalar(select(t.runtime_account_save_intent.c.state)) == "confirmed"
        assert conn.scalar(select(func.count()).select_from(t.runtime_account_model)) == 2
    folder = tmp_path / "runtime/accounts" / row["id"]
    assert {p.name for p in folder.iterdir()} == {"token"}
    assert (folder / "token").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("bad", ("owner", "revision", "fingerprint", "expired"))
def test_save_bound_to_owner_revision_fingerprint_ttl(engine, db, tmp_path, owner, bad):
    box = WorkerBox(engine, tmp_path)
    item = passed(engine, box, owner)
    other_owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=other_owner, kind="owner", name="Other"))
    with engine.begin() as conn, pytest.raises(a.AccountError):
        a.save_draft(
            conn,
            other_owner if bad == "owner" else owner,
            item["id"],
            item["revision"] + (bad == "revision"),
            "different" if bad == "fingerprint" else item["fingerprint"],
            now=item["expires_at"] if bad == "expired" else None,
        )
    assert db.scalar(select(func.count()).select_from(t.runtime_account_save_intent)) == 0


def test_two_connections_save_one_draft(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    item = passed(engine, box, owner)
    barrier = threading.Barrier(2, timeout=5)

    def save(_):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            barrier.wait()
            try:
                return a.save_draft(conn, owner, item["id"], item["revision"], item["fingerprint"])
            except a.AccountError as error:
                assert error.code == "revision_conflict"
                return None

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        results = tuple(pool.map(save, range(2)))
    assert sum(v is not None for v in results) == 1
    a.reconcile_saves(engine, tmp_path, box)
    assert db.scalar(select(func.count()).select_from(t.runtime_account)) == 1


def test_order_locked_account_and_revision_commands(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    for _ in range(2):
        a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.begin() as conn:
        rows = a.list_accounts(conn, "claude")
    with engine.begin() as locked:
        assert account_lock(locked, rows[0]["id"])
        with engine.begin() as conn:
            a.set_order(conn, "claude", tuple((r["id"], r["revision"]) for r in reversed(rows)))
        with pytest.raises(a.AccountError, match="account_busy"):
            a.remove_account(engine, tmp_path, rows[0]["id"], rows[0]["revision"] + 1)
    with engine.begin() as conn:
        reordered = a.list_accounts(conn, "claude")
        assert tuple(r["id"] for r in reordered) == tuple(r["id"] for r in reversed(rows))
        a.set_account_enabled(conn, reordered[0]["id"], reordered[0]["revision"], False)
        with pytest.raises(a.AccountError, match="revision_conflict"):
            a.set_account_enabled(conn, reordered[0]["id"], reordered[0]["revision"], True)
        a.set_auto_switch(conn, "claude", 1, False)
        assert a.cli_settings(conn, "claude")["auto_switch"] is False


def test_draft_cancel_expire_and_form_fingerprint(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    first, second = draft(engine, box, owner), draft(engine, box, owner)
    assert first["fingerprint"] == second["fingerprint"]
    with engine.begin() as conn:
        changed = a.create_draft(
            conn, owner, form(custom_origin="https://EXAMPLE.test:443", api_path="/v1"), "fake-" + uuid4().hex
        )
        assert changed["fingerprint"] != first["fingerprint"]
        assert "credential_ciphertext" not in a.read_draft(conn, owner, first["id"])
        a.cancel_draft(conn, owner, first["id"], first["revision"])
        a.expire_drafts(conn, now=second["expires_at"] + timedelta(seconds=1))
    rows = db.execute(select(t.runtime_account_draft)).mappings().all()
    assert all(r["credential_ciphertext"] is None for r in rows)


def test_replace_key_and_failed_undo_preserves_folder(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    old = db.execute(select(t.runtime_account)).mappings().one()
    db.rollback()
    item = passed(engine, box, owner, account_id=old["id"])
    intent = intend(engine, owner, item)
    path = tmp_path / "runtime/accounts" / old["id"] / "token"
    before = path.read_bytes()

    def crash(at):
        if at == "fsync":
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        a.process_save(engine, tmp_path, box, intent, checkpoint=crash)
    assert path.read_bytes() == before
    a.reconcile_saves(engine, tmp_path, box)
    assert path.read_bytes() != before
    row = db.execute(select(t.runtime_account)).mappings().one()
    assert row["epoch"] == old["epoch"] + 1
    assert int(row["credential_version"]) == int(old["credential_version"]) + 1
    db.rollback()
    broken = passed(engine, box, owner, account_id=old["id"])
    intend(engine, owner, broken)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account_draft)
            .where(t.runtime_account_draft.c.id == broken["id"])
            .values(credential_ciphertext=b"invalid")
        )
    a.reconcile_saves(engine, tmp_path, box)
    a.reconcile_saves(engine, tmp_path, box)
    assert path.is_file()
    assert db.scalar(select(func.count()).select_from(t.runtime_account)) == 1


def test_import_once_two_workers_and_changed_settings_ignored(engine, db, tmp_path):
    from aegisflow.admin.runtime import add_account
    from aegisflow.settings import Settings

    account = add_account(engine, tmp_path, "anthropic", "Old", lambda: "fake-" + uuid4().hex)
    settings = Settings(database_url=str(engine.url), data_dir=tmp_path, claude_account=account)
    barrier = threading.Barrier(2, timeout=5)

    def run(_):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            barrier.wait()
            a.import_legacy(conn, settings)

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        tuple(pool.map(run, range(2)))
    with engine.begin() as conn:
        a.import_legacy(
            conn, settings.model_copy(update={"claude_account": uuid4().hex, "codex_account": uuid4().hex})
        )
    assert db.scalar(select(func.count()).select_from(t.runtime_account_import)) == 2
    assert (
        db.scalar(
            select(t.runtime_account_import.c.account_id).where(
                t.runtime_account_import.c.provider == "anthropic"
            )
        )
        == account
    )


def test_stale_replacement_cannot_overwrite_new_key(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    identity = db.scalar(select(t.runtime_account.c.id))
    db.rollback()
    first = passed(engine, box, owner, account_id=identity)
    stale = passed(engine, box, owner, account_id=identity)
    a.process_save(engine, tmp_path, box, intend(engine, owner, first))
    with pytest.raises(a.AccountError, match="credential_changed"):
        intend(engine, owner, stale)


def test_two_replacement_intents_and_revoke_before_write(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    identity = db.scalar(select(t.runtime_account.c.id))
    db.rollback()
    first = passed(engine, box, owner, account_id=identity)
    other = passed(engine, box, owner, account_id=identity)
    intent = intend(engine, owner, first)
    with pytest.raises(a.AccountError, match="account_busy"):
        intend(engine, owner, other)
    with engine.begin() as conn:
        revision = conn.scalar(select(t.runtime_account.c.revision))
    a.remove_account(engine, tmp_path, identity, revision)
    a.process_save(engine, tmp_path, box, intent)
    a.reconcile_saves(engine, tmp_path, box)
    path = tmp_path / "runtime/accounts" / identity / "token"
    assert not path.exists()
    assert db.scalar(select(t.runtime_account.c.status)) == "revoked"
    assert (
        db.scalar(
            select(t.runtime_account_draft.c.credential_ciphertext).where(
                t.runtime_account_draft.c.id == first["id"]
            )
        )
        is None
    )


def test_replacement_intent_database_guard(engine, db, tmp_path, owner):
    from sqlalchemy.exc import IntegrityError

    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    identity = db.scalar(select(t.runtime_account.c.id))
    db.rollback()
    item = passed(engine, box, owner, account_id=identity)
    with engine.begin() as conn, pytest.raises(IntegrityError) as error:
        conn.execute(
            insert(t.runtime_account_save_intent).values(
                id=uuid4().hex,
                draft_id=item["id"],
                owner_id=owner,
                draft_revision=item["revision"],
                draft_fingerprint=item["fingerprint"],
                credential_version=item["credential_version"],
                target_account_id=uuid4().hex,
            )
        )
    assert getattr(getattr(error.value.orig, "diag", None), "constraint_name", None) == (
        "ck_runtime_account_save_intent_check"
    )


def test_list_keyset_and_query_plan(engine, db, tmp_path):
    from aegisflow.admin.runtime import add_account

    for _ in range(3):
        add_account(engine, tmp_path, "anthropic", "Local", lambda: "fake-" + uuid4().hex)
    first = a.list_accounts(db, "claude", limit=1)
    remaining = a.list_accounts(db, "claude", after=(first[0]["position"], first[0]["id"]))
    assert len(first) == 1 and len(remaining) == 2
    assert first[0]["id"] not in {r["id"] for r in remaining}
    plan = db.scalars(
        text(
            "EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM runtime_account "
            "WHERE provider='anthropic' AND status='active' "
            "AND (position,id) > (:position,:id) ORDER BY position,id LIMIT 100"
        ),
        {"position": first[0]["position"], "id": first[0]["id"]},
    ).one()
    assert plan is not None
    assert plan[0]["Plan"]["Actual Rows"] == 2


def test_cancel_fences_check_completion(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    item = draft(engine, box, owner)
    with engine.begin() as conn:
        claim = a.claim_draft(conn, item["id"], "first")
    assert claim is not None
    with engine.begin() as conn:
        a.cancel_draft(conn, owner, item["id"], claim["revision"])
    with engine.begin() as conn:
        assert not a.finish_check(conn, claim, "first", "ok", {"lines": [], "models": []})
    assert db.scalar(select(t.runtime_account_draft.c.state)) == "cancelled"


def test_failed_new_save_cleans_only_intent_target(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    item = passed(engine, box, owner)
    identity = intend(engine, owner, item)
    with engine.connect() as conn:
        target = conn.scalar(select(t.runtime_account_save_intent.c.target_account_id))
    target_path = tmp_path / "runtime/accounts" / target
    target_path.mkdir(parents=True)
    (target_path / "token").write_bytes(b"partial")
    unrelated = target_path.parent / uuid4().hex
    unrelated.mkdir()
    (unrelated / "token").write_bytes(b"untouched")
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account_draft)
            .where(t.runtime_account_draft.c.id == item["id"])
            .values(credential_ciphertext=b"invalid")
        )
    a.reconcile_saves(engine, tmp_path, box)
    a.reconcile_saves(engine, tmp_path, box)
    assert not target_path.exists()
    assert (unrelated / "token").read_bytes() == b"untouched"
    assert (
        db.scalar(
            select(t.runtime_account_save_intent.c.state).where(
                t.runtime_account_save_intent.c.id == identity
            )
        )
        == "failed"
    )
    assert db.scalar(select(t.runtime_account_draft.c.credential_ciphertext)) is None
    assert db.scalar(select(func.count()).select_from(t.runtime_account)) == 0


def test_check_lease_reclaim_fences_old_worker(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    item = draft(engine, box, owner)
    with engine.begin() as conn:
        first = a.claim_draft(conn, item["id"], "first")
    assert first is not None
    later = first["lease_expires_at"] + timedelta(seconds=1)
    with engine.begin() as conn:
        second = a.claim_draft(conn, item["id"], "second", now=later)
    with engine.begin() as conn:
        assert not a.finish_check(conn, first, "first", "ok", {"lines": [], "models": []}, now=later)
        assert a.finish_check(conn, second, "second", "ok", {"lines": [], "models": []}, now=later)


def test_replacing_key_refuses_login_file_lock(engine, db, tmp_path, owner):
    import fcntl

    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    identity = db.scalar(select(t.runtime_account.c.id))
    db.rollback()
    item = passed(engine, box, owner, account_id=identity)
    intent = intend(engine, owner, item)
    folder = tmp_path / "runtime/accounts" / identity
    before = (folder / "token").read_bytes()
    with (folder / "login.lock").open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(a.AccountError, match="account_busy"):
            a.process_save(engine, tmp_path, box, intent)
    assert bool((folder / "token").read_bytes() == before)
    assert a.process_save(engine, tmp_path, box, intent)


def test_save_preserves_time_of_model_check(engine, db, tmp_path, owner):
    from datetime import datetime

    box = WorkerBox(engine, tmp_path)
    item = passed(engine, box, owner)
    evidence = {m["model"]: datetime.fromisoformat(m["checked_at"]) for m in item["result"]["models"]}
    a.process_save(engine, tmp_path, box, intend(engine, owner, item))
    rows = db.execute(select(t.runtime_account_model)).mappings().all()
    assert {r["model"]: r["checked_at"] for r in rows} == evidence


def test_order_new_and_replacement_preserves_state(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    for _ in range(2):
        a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.begin() as conn:
        rows = a.list_accounts(conn, "claude")
        a.set_order(conn, "claude", tuple((r["id"], r["revision"]) for r in reversed(rows)))
    with engine.begin() as conn:
        rows = a.list_accounts(conn, "claude")
        a.set_account_enabled(conn, rows[0]["id"], rows[0]["revision"], False)
        ordered = [r["id"] for r in rows]
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.connect() as conn:
        rows = a.list_accounts(conn, "claude")
    assert [r["id"] for r in rows[:2]] == ordered and rows[2]["position"] > rows[1]["position"]
    first = rows[0]
    a.process_save(
        engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner, account_id=first["id"]))
    )
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == first["id"]))
            .mappings()
            .one()
        )
    assert row["position"] == first["position"] and row["enabled"] is False


def test_sweep_revoked_is_idempotent_and_scoped(engine, db, tmp_path):
    from aegisflow.admin.runtime import add_account

    revoked = add_account(engine, tmp_path, "anthropic", "A", lambda: "fake-" + uuid4().hex)
    active = add_account(engine, tmp_path, "anthropic", "B", lambda: "fake-" + uuid4().hex)
    other = tmp_path / "runtime/accounts" / uuid4().hex
    other.mkdir()
    (other / "token").write_bytes(b"other")
    with engine.begin() as conn:
        a.revoke_row(conn, revoked, 1)
    assert (tmp_path / "runtime/accounts" / revoked / "token").exists()
    a.sweep_revoked(engine, tmp_path)
    a.sweep_revoked(engine, tmp_path)
    assert not (tmp_path / "runtime/accounts" / revoked / "token").exists()
    assert (tmp_path / "runtime/accounts" / active / "token").exists()
    assert (other / "token").exists()


def test_reconcile_continues_after_disk_error(engine, db, tmp_path, owner, monkeypatch):
    box = WorkerBox(engine, tmp_path)
    first = intend(engine, owner, passed(engine, box, owner))
    second = intend(engine, owner, passed(engine, box, owner))
    original = a.process_save

    def fail_one(engine, data_dir, box, identity):
        if identity == first:
            raise OSError("disk")
        return original(engine, data_dir, box, identity)

    monkeypatch.setattr(a, "process_save", fail_one)
    assert a.reconcile_saves(engine, tmp_path, box) == 1
    with engine.connect() as conn:
        states = dict(
            conn.execute(
                select(t.runtime_account_save_intent.c.id, t.runtime_account_save_intent.c.state)
            ).all()
        )
    assert states[first] == "intended"
    assert states[second] == "confirmed"


@pytest.mark.parametrize("damage", ("missing", "mode", "folder", "symlink", "kind", "directory", "owner"))
def test_credential_scan_marks_once_without_touching_file(engine, db, tmp_path, owner, monkeypatch, damage):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    row = db.execute(select(t.runtime_account)).mappings().one()
    path = tmp_path / "runtime/accounts" / row["id"] / "token"
    if damage == "missing":
        path.unlink()
    elif damage == "mode":
        path.chmod(0o644)
    elif damage == "folder":
        path.parent.chmod(0o755)
    elif damage == "symlink":
        path.rename(path.with_name("target"))
        path.symlink_to("target")
    elif damage == "kind":
        with engine.begin() as conn:
            conn.execute(update(t.runtime_account).values(provider="openai", kind="chatgpt", auth_style=None))
    elif damage == "directory":
        path.unlink()
        path.mkdir()
    else:
        monkeypatch.setattr(a.os, "getuid", lambda: -1)
    before = path.lstat() if path.exists() else None
    a.check_credentials(engine, tmp_path)
    changed = db.execute(select(t.runtime_account)).mappings().one()
    assert changed["needs_signin_code"] == "credential_missing"
    assert changed["epoch"] == row["epoch"] + 1
    assert changed["revision"] == row["revision"] + 1
    monkeypatch.setattr(a.time, "monotonic", lambda: 1e20)
    a.check_credentials(engine, tmp_path)
    assert dict(db.execute(select(t.runtime_account)).mappings().one()) == dict(changed)
    assert (path.lstat() if path.exists() else None) == before


def test_credential_scan_busy_then_next_round(engine, db, tmp_path, owner, monkeypatch):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    row = db.execute(select(t.runtime_account)).mappings().one()
    (tmp_path / "runtime/accounts" / row["id"] / "token").unlink()
    with a._account_guard(engine, row["id"]):
        a.check_credentials(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None
    monkeypatch.setattr(a.time, "monotonic", lambda: 1e20)
    a.sweep_revoked(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_code)) == "credential_missing"


@pytest.mark.parametrize("point", ("fsync", "rename", "file_written"))
@pytest.mark.parametrize("existing", (False, True))
def test_reset_foreign_box_ends_old_save_and_allows_new_save(engine, db, tmp_path, owner, point, existing):
    from aegisflow.admin.runtime import reset_box
    from aegisflow.runtime.sealed_box import BoxError

    box = WorkerBox(engine, tmp_path)
    if existing:
        a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
        account_id = db.scalar(select(t.runtime_account.c.id))
        item = passed(engine, box, owner, account_id=account_id)
    else:
        item = passed(engine, box, owner)
    intent = intend(engine, owner, item)

    def crash(at):
        if at == point:
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError, match="crash"):
        a.process_save(engine, tmp_path, box, intent, checkpoint=crash)
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(BoxError, match="box_invalid"):
        WorkerBox(engine, other)
    # Tệp dở nằm trên máy chạy reset, tương tự ổ dữ liệu được chuyển máy.
    import shutil

    shutil.copytree(tmp_path / "runtime/accounts", other / "runtime/accounts")
    reset_box(engine, other)
    assert not list((other / "runtime/accounts").rglob("token"))
    assert (
        db.scalar(
            select(t.runtime_account_save_intent.c.result_code).where(
                t.runtime_account_save_intent.c.id == intent
            )
        )
        == "box_reset"
    )
    assert (
        db.scalar(
            select(t.runtime_account_draft.c.credential_ciphertext).where(
                t.runtime_account_draft.c.id == item["id"]
            )
        )
        is None
    )
    assert not list((other / "runtime/accounts").rglob(".save-*"))
    assert not a.process_save(engine, other, box, intent)
    fresh = WorkerBox(engine, other)
    a.process_save(engine, other, fresh, intend(engine, owner, passed(engine, fresh, owner)))
    assert db.scalar(select(func.count()).select_from(t.runtime_account)) == (2 if existing else 1)
    assert db.scalar(select(t.audit_log.c.action).where(t.audit_log.c.action == "account.reset_box"))


def test_credential_scan_throttles_then_save_clears_flag(engine, db, tmp_path, owner, monkeypatch):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    row = db.execute(select(t.runtime_account)).mappings().one()
    clock = [100.0]
    monkeypatch.setattr(a.time, "monotonic", lambda: clock[0])
    a.check_credentials(engine, tmp_path)
    (tmp_path / "runtime/accounts" / row["id"] / "token").unlink()
    clock[0] += 59
    a.sweep_revoked(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None
    clock[0] += 1
    a.sweep_revoked(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_code)) == "credential_missing"
    with pytest.raises(a.AccountError, match="credential_changed"):
        a.read_credential(
            engine, tmp_path, {"account_id": row["id"], "credential_version": row["credential_version"]}
        )
    a.process_save(
        engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner, account_id=row["id"]))
    )
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None
    assert db.scalar(select(t.runtime_account.c.needs_signin_code)) is None


def test_credential_scan_skips_live_attempt_until_closed(
    engine, db, tmp_path, owner, monkeypatch, make_project, seed_gate
):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    row = db.execute(select(t.runtime_account)).mappings().one()
    (tmp_path / "runtime/accounts" / row["id"] / "token").unlink()
    seeded = seed_gate(make_project("credential-busy"))
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == seeded.project_id))
        conn.execute(
            insert(t.runtime_profile).values(
                id="scan-profile",
                cli="claude",
                cli_version="fake",
                os="linux",
                backend="fake",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=seeded.project_id,
                attempt_id=attempt,
                profile_id="scan-profile",
                account_id=row["id"],
                account_epoch=row["epoch"],
                container_name="fake",
            )
        )
    a.check_credentials(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None
    with engine.begin() as conn:
        conn.execute(update(t.runtime_attempt).values(closed_at=func.now(), extinction="confirmed"))
    monkeypatch.setattr(a.time, "monotonic", lambda: 1e20)
    a.check_credentials(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_code)) == "credential_missing"


@pytest.mark.parametrize("name", ("token", "auth.json"))
def test_credential_scan_keeps_old_codex_row_without_kind(engine, db, tmp_path, owner, name):
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    row = db.execute(select(t.runtime_account)).mappings().one()
    path = tmp_path / "runtime/accounts" / row["id"] / "token"
    path.rename(path.with_name(name))
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).values(provider="openai", kind=None, auth_style=None))
    a.check_credentials(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None


def test_credential_scan_ignores_a_passing_machine_error(engine, db, tmp_path, owner, monkeypatch):
    import errno

    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))

    def full(*_args, **_kwargs):
        raise OSError(errno.EMFILE, "too many open files")

    monkeypatch.setattr(a, "_credential_present", full)
    a.check_credentials(engine, tmp_path)
    assert db.scalar(select(t.runtime_account.c.needs_signin_at)) is None


def test_checked_replacement_clears_quota_rate_limit_and_probe(engine, db, tmp_path, owner, run_seed):  # noqa: F811
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    p, r, run_id = run_seed()
    with engine.begin() as conn:
        attempt_id = uuid4().hex
        conn.execute(
            insert(t.attempt).values(
                project_id=p,
                request_id=r,
                id=attempt_id,
                stage_run_id=run_id,
                generation=1,
                policy_epoch=0,
                ended_at=func.now(),
                holds_write=False,
            )
        )
        old = conn.execute(select(t.runtime_account)).one()
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == old.id)
            .values(
                quota_exhausted_at=func.now(),
                quota_reset_at=func.now(),
                next_try_at=func.now(),
                rate_limited_until=func.now(),
                probe_lease_expires_at=func.now(),
                probe_project_id=p,
                probe_attempt_id=attempt_id,
            )
        )
    a.process_save(
        engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner, account_id=old.id))
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_account)).one()
        assert row.epoch == old.epoch + 1
        assert all(
            getattr(row, name) is None
            for name in (
                "quota_exhausted_at",
                "quota_reset_at",
                "next_try_at",
                "rate_limited_until",
                "probe_project_id",
                "probe_attempt_id",
                "probe_lease_expires_at",
            )
        )


def test_subscription_token_cannot_be_disguised_as_api_key(engine, db, tmp_path, owner):
    WorkerBox(engine, tmp_path)
    marker = "sk-ant-" + "oat01-" + uuid4().hex * 2
    with engine.begin() as conn, pytest.raises(a.AccountError, match="key_invalid"):
        a.create_draft(conn, owner, form(), marker)
    with pytest.raises(a.AccountError, match="key_invalid"):
        a.add_local_account(engine, tmp_path, "anthropic", "Old", marker)
    assert db.scalar(select(func.count()).select_from(a.DRAFT)) == 0
    assert not (tmp_path / "runtime/accounts").exists()


def test_worker_removes_revoked_legacy_token_files(engine, db, tmp_path):
    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(a.ACCOUNT).values(
                id=identity,
                provider="anthropic",
                kind="setup_token",
                label="Old",
                status="revoked",
                enabled=False,
                revoked_at=func.now(),
            )
        )
    folder = tmp_path / "runtime/accounts" / identity
    folder.mkdir(parents=True, mode=0o700)
    for name in ("token", ".save-local", ".save-old"):
        (folder / name).write_bytes(uuid4().hex.encode())
    assert a.sweep_revoked(engine, tmp_path) == 1
    assert all(not (folder / name).exists() for name in ("token", ".save-local", ".save-old"))
    assert a.sweep_revoked(engine, tmp_path) == 0


def test_worker_removes_orphaned_legacy_save(engine, db, tmp_path, owner):
    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(a.DRAFT).values(
                id="legacy-draft",
                owner_id=owner,
                fingerprint="checked",
                credential_version="1",
                form={"provider": "anthropic", "kind": "setup_token", "label": "Old"},
                state="checked",
                checked_revision=1,
                checked_fingerprint="checked",
                result_code="ok",
                credential_ciphertext=uuid4().bytes,
                encryption_key_id="old-key",
            )
        )
        conn.execute(
            insert(a.INTENT).values(
                id="legacy-intent",
                draft_id="legacy-draft",
                owner_id=owner,
                draft_revision=1,
                draft_fingerprint="checked",
                target_account_id=identity,
                credential_version="1",
            )
        )
        conn.execute(
            update(a.INTENT).values(state="failed", result_code="signin_required", completed_at=func.now())
        )
        conn.execute(
            update(a.DRAFT).values(
                state="failed", revision=2, credential_ciphertext=None, encryption_key_id=None
            )
        )
    folder = tmp_path / "runtime/accounts" / identity
    folder.mkdir(parents=True, mode=0o700)
    for name in ("token", ".save-legacy-intent"):
        (folder / name).write_bytes(uuid4().hex.encode())
    assert a.sweep_revoked(engine, tmp_path) == 1
    assert not (folder / "token").exists()
    assert not (folder / ".save-legacy-intent").exists()


def test_worker_removes_closed_legacy_signin_folder(engine, db, tmp_path, owner):
    from aegisflow.runtime import account_signin as signin

    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_signin_session).values(
                id=identity,
                owner_id=owner,
                cli="claude",
                method="device",
                label="Old",
                state="cancelled",
                expires_at=func.now() + text("interval '10 minutes'"),
            )
        )
    folder = tmp_path / "runtime/signin" / identity
    folder.mkdir(parents=True, mode=0o700)
    (folder / "token").write_bytes(uuid4().hex.encode())
    assert signin.recover_sessions(engine, tmp_path) == 1
    assert not folder.exists()
    assert signin.recover_sessions(engine, tmp_path) == 0


def test_signin_never_stores_a_bare_anthropic_credential(engine, db, tmp_path):
    from aegisflow.runtime.accounts import store_signin

    identity = uuid4().hex
    with pytest.raises(a.AccountError, match="kind_invalid"):
        store_signin(
            engine,
            tmp_path,
            identity,
            b"value",
            provider="anthropic",
            label="Test",
            identity_key=None,
        )
    assert not (tmp_path / "runtime/accounts" / identity).exists()


def test_two_concurrent_model_jobs_on_account_only_one_created(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    assert a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.connect() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
    barrier = threading.Barrier(2, timeout=10)

    def create(purpose):
        barrier.wait()
        try:
            with engine.begin() as conn:
                a.create_draft(conn, owner, form(), None, account_id=identity, purpose=purpose)
            return "created"
        except a.AccountError as error:
            return error.code

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ("check", "models")))
    assert sorted(results) == ["account_busy", "created"]
