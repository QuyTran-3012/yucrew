"""Kiểm kích hoạt Registry với Library đã ghim."""

import pytest
from sqlalchemy import insert, select, update

from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import Bundle
from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403
from tests.api.test_agent_activation import activate
from tests.api.test_agent_activation import ready as ready
from tests.k22.test_c11 import release as release


def checked_library(client, headers, digest):
    result = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": "plan", "changes": {"library": {"global": {"library_digest": digest}}}},
        headers=headers | {"Idempotency-Key": "create-lib"},
    )
    assert result.status_code == 200
    url = "/api/v1/agent-drafts/" + result.json()["value"]["id"]
    view = client.get(url)
    result = client.post(
        url + "/check",
        json={"revision": 1},
        headers=headers | {"Idempotency-Key": "check-lib", "If-Match": view.headers["etag"]},
    )
    assert result.status_code == 200
    view = client.get(url)
    assert view.json()["state"] == "checked"
    return url, view


@pytest.mark.parametrize("reason", ["rights", "outdated", "missing"])
def test_activation_rechecks_library(client, signed_in, ready, release, engine, owner, reason):
    url, draft = checked_library(client, signed_in, release)
    version = "c" * 64
    with engine.begin() as conn:
        if reason == "missing":
            row = conn.execute(
                select(t.agent_snapshot).where(t.agent_snapshot.c.version == draft.json()["checkedDigest"])
            ).one()
            bundle = Bundle.model_validate(row.content)
            assert bundle.library_policy is not None
            policy = bundle.library_policy.model_copy(update={"library_digest": "a" * 64})
            altered = bundle.model_copy(update={"library_policy": policy})
            content = altered.model_dump(mode="json")
            conn.execute(
                insert(t.agent_snapshot).values(
                    version=version,
                    base_version=ready[1].version,
                    content=content,
                    content_digest=av.content_digest(content),
                    subject=altered.subject.model_dump(mode="json"),
                    origin="edited",
                )
            )
            conn.execute(
                update(t.agent_draft)
                .where(t.agent_draft.c.id == draft.json()["id"])
                .values(checked_digest=version)
            )
        else:
            source = "f" * 64
            conn.execute(
                insert(t.library_item).values(
                    release_digest=release,
                    item_id="test-rule",
                    item_digest="d" * 64,
                    kind="rule",
                    source_digests=[source],
                    parent_digests=[],
                )
            )
            conn.execute(
                insert(t.library_revocation).values(
                    source_digest=source, reason=reason, revision=1, actor_id=owner
                )
            )
    if reason == "missing":
        answer = activate(client, signed_in, url, draft, digest=version)
    else:
        answer = activate(client, signed_in, url, draft)
    assert (answer.status_code, answer.json()["code"]) == (
        409,
        "library_missing" if reason == "missing" else "library_revoked",
    )


def test_activation_replay_and_history_after_rights(client, signed_in, ready, release, engine, owner):
    url, draft = checked_library(client, signed_in, release)
    first = activate(client, signed_in, url, draft)
    assert first.status_code == 200, first.json()["code"]
    source = "f" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason="rights", revision=1, actor_id=owner
            )
        )
    assert activate(client, signed_in, url, draft).json() == first.json()
    item = client.get("/api/v1/agent-registry/history").json()["items"][0]
    assert item["rollbackAvailable"] is False
    assert item["libraryVersion"] == "r1"
    assert item["libraryRevoked"] is True


@pytest.mark.parametrize("reason", ["rights", "outdated"])
def test_rollback_revocation_policy(client, signed_in, ready, release, engine, owner, reason):
    from tests.api.test_agent_activation import registry_command

    url, draft = checked_library(client, signed_in, release)
    assert activate(client, signed_in, url, draft).status_code == 200
    assert (
        registry_command(
            client, signed_in, "use-installed", 1, confirmUnevaluated=True, discardEdits=True
        ).status_code
        == 200
    )
    source = "f" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason=reason, revision=1, actor_id=owner
            )
        )
    history = client.get("/api/v1/agent-registry/history").json()["items"]
    assert history[0]["libraryVersion"] is None
    assert history[0]["libraryRevoked"] is False
    assert history[1]["libraryVersion"] == "r1"
    assert history[1]["libraryRevoked"] is (reason == "rights")
    assert history[-1]["rollbackAvailable"] is (reason == "outdated")
    response = registry_command(client, signed_in, "rollback", 2, version=draft.json()["checkedDigest"])
    assert response.status_code == (200 if reason == "outdated" else 409)
    if reason == "rights":
        assert response.json()["code"] == "library_revoked"


def test_changed_snapshot_library_file_is_refused(client, signed_in, ready, release, engine):
    url, draft = checked_library(client, signed_in, release)
    with engine.begin() as conn:
        row = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == draft.json()["checkedDigest"])
        ).one()
        bundle = Bundle.model_validate(row.content)
        files = list(bundle.files)
        index = next(i for i, f in enumerate(files) if f.path == "library/foundation/rules.md")
        files[index] = files[index].model_copy(update={"data": files[index].data + "\nchanged\n"})
        subject = bundle.subject.model_copy(update={"configuration": "c" * 64})
        altered = bundle.model_copy(update={"files": tuple(files), "subject": subject})
        content = altered.model_dump(mode="json")
        conn.execute(
            insert(t.agent_snapshot).values(
                version=altered.version,
                base_version=ready[1].version,
                content=content,
                content_digest=av.content_digest(content),
                subject=subject.model_dump(mode="json"),
                origin="edited",
            )
        )
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft.json()["id"])
            .values(checked_digest=altered.version)
        )
    answer = activate(client, signed_in, url, draft, digest=altered.version)
    assert (answer.status_code, answer.json()["code"]) == (409, "snapshot_invalid")


@pytest.mark.parametrize("other_library", [False, True])
def test_evidence_is_bound_to_library_version(
    client, signed_in, ready, release, engine, tmp_path, other_library
):
    from tests.evaluation import support as s

    url, draft = checked_library(client, signed_in, release)
    subject = ready[1].subject
    if other_library:
        from aegisflow.library.loader import read_library
        from aegisflow.library.registry import default_policy
        from tests.k22.library_support import small_library

        other = read_library(small_library(tmp_path / "other-library", (("e" * 64, None),)))
        assert other.digest != release
        subject = av.with_library(ready[1], other.files, default_policy(other.digest)).subject
    s.import_runs(engine, ready[0], s.scored(s.case_of(ready[0]), subject))
    answer = activate(client, signed_in, url, draft, confirmUnevaluated=False)
    assert (answer.status_code, answer.json()["code"]) == (409, "evaluation_missing")


@pytest.mark.parametrize("revocation_first", [True, False])
def test_activation_races_real_withdrawal(
    client, signed_in, ready, release, engine, owner, app, settings, monkeypatch, revocation_first
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from aegisflow.evaluation import pointer
    from aegisflow.library import lifecycle, withdrawal

    url, draft = checked_library(client, signed_in, release)
    source = "f" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
    prepared = withdrawal.prepare(engine)
    barrier = Barrier(2, timeout=15)
    proceed = Event()
    original_lock = lifecycle._lock
    original_pointer = pointer.lock_latest

    def before_lock(conn):
        if revocation_first:
            conn.exec_driver_sql("SET LOCAL application_name = 'c12-activation'")
            barrier.wait()
        return original_lock(conn)

    def before_pointer(conn):
        if not revocation_first:
            barrier.wait()
            assert proceed.wait(15)
        return original_pointer(conn)

    def withdrawal_lock(conn):
        if not revocation_first:
            conn.exec_driver_sql("SET LOCAL application_name = 'c12-withdrawal'")
        return original_lock(conn)

    def wait_for_lock(name):
        query = text(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name=:name AND wait_event='advisory'"
        )
        for _ in range(300):
            with engine.connect() as observer:
                if observer.scalar(query, {"name": name}):
                    return
            Event().wait(0.02)
        pytest.fail("Không thấy giao dịch chờ khóa")

    monkeypatch.setattr(withdrawal, "_lock", withdrawal_lock)
    monkeypatch.setattr(lifecycle, "_lock", before_lock)
    monkeypatch.setattr(pointer, "lock_latest", before_pointer)

    def activation():
        tab = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return activate(tab, signed_in, url, draft)

    def revoke():
        with engine.begin() as conn:
            withdrawal.revoke(conn, prepared, source, reason="rights", actor_id=owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        if revocation_first:
            with engine.begin() as conn:
                withdrawal.revoke(conn, prepared, source, reason="rights", actor_id=owner)
                future = pool.submit(activation)
                barrier.wait()
                wait_for_lock("c12-activation")
            answer = future.result(timeout=20)
            assert (answer.status_code, answer.json()["code"]) == (409, "library_revoked")
        else:
            future = pool.submit(activation)
            barrier.wait()
            revoking = pool.submit(revoke)
            wait_for_lock("c12-withdrawal")
            proceed.set()
            answer = future.result(timeout=20)
            revoking.result(timeout=20)
            assert answer.status_code == 200
    with engine.connect() as conn:
        count = conn.scalar(select(t.evaluation_version.c.revision))
    assert (count is None) is revocation_first


@pytest.mark.parametrize("reason", ["rights", "outdated"])
def test_use_installed_rejects_revoked_library(client, signed_in, ready, release, engine, owner, app, reason):
    from tests.api.test_agent_activation import registry_command

    _, draft = checked_library(client, signed_in, release)
    with engine.begin() as conn:
        row = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == draft.json()["checkedDigest"])
        ).one()
        app.state.agent_bundle = Bundle.model_validate(row.content)
        source = "f" * 64
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason=reason, revision=1, actor_id=owner
            )
        )
    answer = registry_command(client, signed_in, "use-installed", confirmUnevaluated=True)
    assert (answer.status_code, answer.json()["code"]) == (409, "library_revoked")


def test_history_batches_library_and_skips_old_versions(client, signed_in, ready, release, engine):
    from sqlalchemy import event

    from tests.api.test_agent_activation import registry_command

    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert client.get("/api/v1/agent-registry/history").status_code == 200
        assert not any("library_release" in sql for sql in statements)
        url, draft = checked_library(client, signed_in, release)
        assert activate(client, signed_in, url, draft, pointer=1).status_code == 200
        statements.clear()
        assert client.get("/api/v1/agent-registry/history").status_code == 200
        assert sum("library_release" in sql for sql in statements) == 1
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_rollback_and_history_without_approved_release(client, signed_in, ready, release, engine):
    from tests.api.test_agent_activation import registry_command

    url, draft = checked_library(client, signed_in, release)
    assert activate(client, signed_in, url, draft).status_code == 200
    back = registry_command(client, signed_in, "use-installed", 1, confirmUnevaluated=True, discardEdits=True)
    assert back.status_code == 200
    with engine.begin() as conn:
        # Trigger cấm rút duyệt; tắt nó để dựng tình huống dữ liệu bị khôi phục thiếu.
        conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        conn.execute(
            update(t.library_release)
            .where(t.library_release.c.digest == release)
            .values(state="draft", approved_by=None, approved_at=None, receipt_digest=None)
        )
    history = client.get("/api/v1/agent-registry/history").json()["items"]
    assert history[0]["libraryVersion"] is None
    assert history[0]["libraryRevoked"] is False
    assert history[1]["libraryVersion"] == "r1"
    assert history[1]["libraryRevoked"] is False
    assert [item["rollbackAvailable"] for item in history if item["version"] != ready[1].version] == [False]
    answer = registry_command(client, signed_in, "rollback", 2, version=draft.json()["checkedDigest"])
    assert (answer.status_code, answer.json()["code"]) == (409, "library_missing")


def test_version_without_library_takes_no_library_lock(client, signed_in, ready, engine):
    from sqlalchemy import event

    from tests.api.test_agent_activation import registry_command

    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(f"{statement} {parameters}")

    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert (
            registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert not [sql for sql in statements if "library_" in sql or "70410022" in sql]


def test_replay_after_revocation_changes_nothing(client, signed_in, ready, release, engine, owner):
    url, draft = checked_library(client, signed_in, release)
    first = activate(client, signed_in, url, draft)
    assert first.status_code == 200

    def stored():
        with engine.connect() as conn:
            return [
                conn.execute(select(table).order_by(*table.primary_key.columns)).all()
                for table in (t.evaluation_version, t.agent_draft, t.agent_snapshot)
            ]

    source = "f" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason="rights", revision=1, actor_id=owner
            )
        )
    before = stored()
    assert activate(client, signed_in, url, draft).json() == first.json()
    assert stored() == before


def test_first_lock_of_every_library_writer_is_the_same(client, signed_in, ready, release, engine):
    """Cùng khóa đầu tiên thì các lệnh xếp hàng, không khóa chéo với kích hoạt."""
    from sqlalchemy import event

    locks = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "advisory" in statement or "FOR UPDATE" in statement:
            locks.append(f"{statement} {parameters}")

    event.listen(engine, "before_cursor_execute", capture)
    try:
        url, draft = checked_library(client, signed_in, release)
        checking = next(i for i, sql in enumerate(locks) if "70410022" in sql)
        assert not any("agent_draft" in sql and "FOR UPDATE" in sql for sql in locks[:checking])
        locks.clear()
        assert activate(client, signed_in, url, draft).status_code == 200
        assert "70410022" in next(
            sql for sql in locks if "agent_draft" in sql or "7041" in sql or "4859" in sql
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
