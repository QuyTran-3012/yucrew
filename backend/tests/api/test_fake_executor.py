import ast
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.db.engine import etag_of
from aegisflow.db.tables import (
    event,
    outbox,
    repository_binding,
    repository_operation,
    repository_profile,
    service_state,
    worker_heartbeat,
)
from aegisflow.events import enqueue
from aegisflow.execution import fake
from aegisflow.execution import outbox as worker


def put(engine, project, topic, key, payload=None):
    with engine.begin() as conn:
        enqueue(conn, project, topic, key, payload or {})


def test_two_drains_do_not_process_an_item_twice(engine, make_project, bind_repository, tmp_path):
    for i in range(20):
        project = make_project(f"race-{i}")
        repo = bind_repository(project)
        operation = f"op-{i}"
        with engine.begin() as conn:
            conn.execute(
                update(repository_profile)
                .where(repository_profile.c.project_id == project)
                .values(can_read=True)
            )
            conn.execute(
                insert(repository_operation).values(
                    project_id=project,
                    id=operation,
                    repository_id=repo,
                    action="check-access",
                    status="running",
                    epoch=0,
                    previous_status="ready",
                )
            )
            enqueue(
                conn,
                project,
                "repository.check_access",
                operation,
                {"repositoryId": repo, "operationId": operation, "epoch": 0},
            )
    barrier = threading.Barrier(2)

    def run():
        barrier.wait(timeout=5)
        return fake.drain(engine, fake.BlobStore(tmp_path))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: run(), range(2))) == 20
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(event).where(event.c.type == "repository")) == 20
        assert (
            conn.scalar(
                select(func.count())
                .select_from(repository_operation)
                .where(repository_operation.c.status == "succeeded")
            )
            == 20
        )
        assert (
            conn.scalar(select(func.count()).select_from(outbox).where(outbox.c.done_at.is_not(None))) == 20
        )


def test_crash_mid_item_is_retried_without_duplicate_runs(engine, make_project):
    project = make_project("crash")
    put(engine, project, "work", "one")

    def crash(conn, item, now):
        conn.execute(
            insert(event).values(
                project_id=project, stream_seq=1, schema_version="1", type="test", payload={}
            )
        )
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        worker.drain(engine, {"work": crash})
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(event)) == 0
        assert conn.execute(select(outbox.c.tries, outbox.c.done_at)).one() == (0, None)
    assert worker.drain(engine, {"work": lambda conn, item, now: None}) == 1


def test_paused_service_or_request_is_left_queued(engine, make_project, make_request):
    project = make_project("paused")
    req = make_request(project, status="paused")
    put(engine, project, "work", "paused", {"request_id": req})
    put(engine, project, "work", "other")
    with engine.begin() as conn:
        conn.execute(insert(service_state).values(paused=True))
    assert worker.drain(engine, {"work": lambda *args: None}) == 0
    with engine.begin() as conn:
        conn.execute(update(service_state).values(paused=False))
    assert worker.drain(engine, {"work": lambda *args: None}) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(outbox.c.done_at).where(outbox.c.dedupe_key == "paused")) is None


def test_topics_owned_by_k04_stay_in_the_outbox(engine, make_project, tmp_path):
    project = make_project("topics")
    put(engine, project, "request.resumed", "one")
    assert fake.drain(engine, fake.BlobStore(tmp_path)) == 0
    with engine.connect() as conn:
        assert conn.execute(select(outbox.c.done_at, outbox.c.tries)).one() == (None, 0)


def test_third_failure_and_failing_item_does_not_block_next(engine, make_project):
    project = make_project("failure")
    put(engine, project, "work", "bad")
    put(engine, project, "work", "good")

    def handle(conn, item, now):
        if item.dedupe_key == "bad":
            raise ValueError("private" + "-details")

    assert worker.drain(engine, {"work": handle}) == 1
    assert worker.drain(engine, {"work": handle}) == 0
    assert worker.drain(engine, {"work": handle}) == 0
    with engine.connect() as conn:
        row = conn.execute(select(outbox).where(outbox.c.dedupe_key == "bad")).one()
        assert row.tries == 3 and row.failed_at is not None and row.error_code == "ValueError"
        assert (
            conn.scalar(select(func.count()).select_from(event).where(event.c.type == "outbox_failed")) == 1
        )


def test_repository_clone_and_sync_finish_with_fake_git(client, signed_in, member_project, engine, tmp_path):
    project = member_project("repo")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile).values(
                project_id=project, ref="profile", can_read=True, can_push=True, can_open_pr=False
            )
        )
    base = f"/api/v1/projects/{project}/repositories"
    response = client.post(
        base,
        json={"url": "https://github.com/example/project", "profileRef": "profile"},
        headers=signed_in | {"Idempotency-Key": "register"},
    )
    assert response.status_code == 201
    repo = response.json()["value"]["repositoryId"]
    assert fake.drain(engine, fake.BlobStore(tmp_path)) == 1
    for action in ("clone", "sync"):
        data = client.get(f"{base}/{repo}").json()["data"]
        response = client.post(
            f"{base}/{repo}/{action}",
            json={"revision": data["revision"]},
            headers=signed_in | {"Idempotency-Key": action, "If-Match": etag_of(repo, data["revision"])},
        )
        assert response.status_code == 202
        assert fake.drain(engine, fake.BlobStore(tmp_path)) == 1
    assert client.get(f"{base}/{repo}").json()["data"]["status"] == "ready"


def test_repository_is_not_busy_after_the_third_failure(
    client, signed_in, member_project, engine, monkeypatch, tmp_path
):
    project = member_project("broken")
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="profile", can_read=True))
    base = f"/api/v1/projects/{project}/repositories"
    response = client.post(
        base,
        json={"url": "https://github.com/example/broken", "profileRef": "profile"},
        headers=signed_in | {"Idempotency-Key": "register"},
    )
    repo = response.json()["value"]["repositoryId"]

    def broken(conn, item, now):
        raise ValueError

    monkeypatch.setattr(fake.fake_repositories, "handler", broken)
    assert [fake.drain(engine, fake.BlobStore(tmp_path)) for _ in range(3)] == [0, 0, 0]
    with engine.connect() as conn:
        row = conn.execute(select(repository_operation)).one()
        assert (row.status, row.error_code) == ("failed", "outbox_failed")
        assert conn.scalar(select(repository_binding.c.status)) == "registered"
        assert conn.scalar(select(outbox.c.failed_at)) is not None
    monkeypatch.undo()
    data = client.get(f"{base}/{repo}").json()["data"]
    retry = client.post(
        f"{base}/{repo}/check-access",
        json={"revision": data["revision"]},
        headers=signed_in | {"Idempotency-Key": "again", "If-Match": etag_of(repo, data["revision"])},
    )
    assert retry.status_code == 202
    assert fake.drain(engine, fake.BlobStore(tmp_path)) == 1


def test_profile_without_read_is_denied(client, signed_in, member_project, engine, tmp_path):
    project = member_project("denied")
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="profile", can_read=True))
    base = f"/api/v1/projects/{project}/repositories"
    response = client.post(
        base,
        json={"url": "https://github.com/example/denied", "profileRef": "profile"},
        headers=signed_in | {"Idempotency-Key": "register"},
    )
    assert response.status_code == 201
    with engine.begin() as conn:
        conn.execute(
            update(repository_profile)
            .where(repository_profile.c.project_id == project)
            .values(can_read=False)
        )
    assert fake.drain(engine, fake.BlobStore(tmp_path)) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(repository_binding.c.status)) == "permission_denied"


def test_executor_has_no_path_to_record_an_approval():
    for path in Path(fake.__file__).parent.glob("*.py"):
        tree = ast.parse(path.read_text())
        assert not any(
            isinstance(node, ast.ImportFrom) and node.module == "aegisflow.api.decisions"
            for node in ast.walk(tree)
        )
        assert not any(isinstance(node, ast.Name) and node.id == "approval" for node in ast.walk(tree))


def test_cli(engine, database_url, tmp_path):
    env = os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)}
    cmd = [sys.executable, "-m", "aegisflow.execution.fake"]
    assert (
        subprocess.run(
            cmd + ["--once"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        ).returncode
        == 0
    )
    assert (
        subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10).returncode
        == 2
    )
    proc = subprocess.Popen(
        cmd + ["--loop"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        # Nhịp đầu tiên chỉ có sau khi đã gắn hàm xử lý tín hiệu; khởi động có thể chậm khi máy bận.
        deadline = time.monotonic() + 30
        beat = select(worker_heartbeat.c.worker_id).where(
            worker_heartbeat.c.worker_id.contains(f"-{proc.pid}-")
        )
        while True:
            with engine.connect() as conn:
                if conn.scalar(beat):
                    break
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_loop_stops_when_the_stop_signal_arrives_twice(engine, db, database_url, tmp_path):
    # uv chuyển tiếp SIGTERM mà cả nhóm tiến trình đã nhận, nên lần hai tới khi lần một còn đang xử lý.
    # Mỗi thư mục dữ liệu chỉ nhận một worker, nên mỗi tiến trình có thư mục riêng.
    folders = [tmp_path / str(number) for number in range(24)]
    for folder in folders:
        folder.mkdir()
    env = os.environ | {"YUCREW_DATABASE_URL": database_url}
    # Giữ đủ 24 tiến trình thật nhưng không nhân pool mặc định trên DB test.
    runner = """
from functools import partial
import runpy
from sqlalchemy import create_engine
from aegisflow.orchestration import worker
worker.make_engine = lambda url: create_engine(
    url, pool_size=1, max_overflow=0, hide_parameters=True,
    connect_args={"connect_timeout": 5},
)
worker.procrastinate.PsycopgConnector = partial(
    worker.procrastinate.PsycopgConnector, min_size=1, max_size=1,
)
runpy.run_module("aegisflow.execution.fake", run_name="__main__")
"""
    command = [sys.executable, "-c", runner, "--loop"]
    processes = [
        subprocess.Popen(command, env=env | {"YUCREW_DATA_DIR": str(folder)}, stderr=subprocess.PIPE)
        for folder in folders
    ]
    try:
        deadline = time.monotonic() + 90  # 24 tiến trình Python cùng khởi động trên máy ít nhân
        while True:
            with engine.connect() as conn:
                beats = tuple(conn.scalars(select(worker_heartbeat.c.worker_id)))
            if all(any(f"-{proc.pid}-" in beat for beat in beats) for proc in processes):
                break
            exited = [proc for proc in processes if proc.poll() is not None]
            errors = [(proc.returncode, proc.communicate(timeout=5)[1].decode()) for proc in exited]
            assert not exited, errors
            assert time.monotonic() < deadline
            time.sleep(0.05)
        for number, proc in enumerate(processes):
            for _ in range(3):
                proc.send_signal(signal.SIGTERM)
                gap = time.perf_counter() + number % 6 * 1e-5
                while time.perf_counter() < gap:
                    pass
        # Tín hiệu tới lúc Python đang thoát thì mã là -SIGTERM; điều cần chứng minh là không treo.
        # 24 tiến trình thoát hết mất khoảng 7 giây trên 4 nhân.
        codes = {proc.wait(timeout=60) for proc in processes}
        errors = [proc.communicate(timeout=5)[1].decode() for proc in processes if proc.returncode == 1]
        assert codes <= {0, -signal.SIGTERM}, errors
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_blocked_request_does_not_starve_other_project(engine, make_project, make_request):
    blocked = make_project("blocked")
    other = make_project("other")
    req = make_request(blocked, status="blocked")
    put(engine, blocked, "work", "blocked", {"request_id": req})
    put(engine, other, "work", "other")
    handled = []
    assert (
        worker.drain(engine, {"work": lambda conn, item, now: handled.append(item.dedupe_key)}, limit=1) == 1
    )
    assert handled == ["other"]
    with engine.connect() as conn:
        assert conn.scalar(select(outbox.c.done_at).where(outbox.c.dedupe_key == "blocked")) is None
