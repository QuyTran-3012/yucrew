"""Đo độ trễ worker trên cơ sở dữ liệu thử nghiệm."""

import argparse
import math
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.events import enqueue
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import load_registry
from sqlalchemy import insert, select
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]


DEADLINE = time.monotonic() + 170


def wait_for(predicate, timeout):
    deadline = min(time.monotonic() + timeout, DEADLINE)
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise TimeoutError("measurement timed out")


def report(name, values):
    values = sorted(values)
    print(
        f"{name}: median={statistics.median(values):.3f}s p95={values[math.ceil(0.95 * len(values)) - 1]:.3f}s max={max(values):.3f}s"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    url = parser.parse_args().database_url
    parsed = make_url(url)
    if parsed.database != "aegisflow_test" or {"dbname", "service", "host", "hostaddr"} & parsed.query.keys():
        parser.error("only aegisflow_test is allowed")
    registry = load_registry(ROOT)
    stage = registry.workflows["small-change"].planning[0]
    policy = EnginePolicy()
    engine = make_engine(url)
    processes = []
    project = uuid.uuid4().hex
    repository = uuid.uuid4().hex
    try:
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ | {
                "YUCREW_DATABASE_URL": url,
                "YUCREW_DATA_DIR": directory + "/artifacts",
                "PROCESS_DIR": directory,
                "HEARTBEAT": str(policy.heartbeat_s),
                "LEASE_TTL": str(policy.lease_ttl_s),
                "BACKOFF": str(policy.backoff_s),
                "PYTHONPATH": str(ROOT / "backend"),
            }

            def start(slow=False):
                args = [
                    sys.executable,
                    "-m",
                    "tests.orchestration.slow_worker" if slow else "aegisflow.orchestration.worker",
                    "--loop",
                ]
                process = subprocess.Popen(
                    args,
                    cwd=ROOT,
                    env=env | ({"SLOW_STAGE": stage} if slow else {}),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                processes.append(process)
                return process

            next_key = 0

            def submit(count):
                nonlocal next_key
                ids = [uuid.uuid4().hex for _ in range(count)]
                with engine.begin() as conn:
                    for request_id in ids:
                        next_key += 1
                        conn.execute(
                            insert(t.request).values(
                                project_id=project,
                                id=request_id,
                                key=f"REQ-{next_key:03d}",
                                title="Measurement",
                                workflow="small-change",
                                status="planning",
                            )
                        )
                        enqueue(
                            conn,
                            project,
                            "request.submitted",
                            f"request.submitted:{request_id}",
                            {"request_id": request_id},
                        )
                return ids

            with engine.begin() as conn:
                conn.execute(insert(t.project).values(id=project, name="Measurement"))
                conn.execute(insert(t.stream_counter).values(project_id=project))
                conn.execute(insert(t.repository_profile).values(project_id=project, ref=repository))
                conn.execute(
                    insert(t.repository_binding).values(
                        project_id=project,
                        id=repository,
                        url="https://github.com/example/repo",
                        identity=repository,
                        default_branch="main",
                        profile_ref=repository,
                        permissions={
                            "can_read": True,
                            "can_push": True,
                            "can_open_pr": True,
                        },
                        permission_revision=1,
                        epoch=0,
                        revision=1,
                        status="ready",
                        clone_path="clones/repo",
                    )
                )
            ids = submit(20)
            worker = start()

            def started(count):
                with engine.connect() as conn:
                    rows = conn.execute(
                        select(t.outbox.c.created_at, t.attempt.c.started_at)
                        .join(
                            t.attempt,
                            (t.attempt.c.project_id == t.outbox.c.project_id)
                            & (t.attempt.c.stage_run_id == t.outbox.c.payload["run_id"].astext),
                        )
                        .where(
                            t.outbox.c.project_id == project,
                            t.outbox.c.topic == "stage.ready",
                            t.attempt.c.generation == 1,
                            t.attempt.c.request_id.in_(ids),
                        )
                    ).all()
                return [(end - begin).total_seconds() for begin, end in rows] if len(rows) >= count else None

            def ready_samples():
                return started(20)

            samples = wait_for(ready_samples, 60)
            report("outbox → attempt, 20 yêu cầu cùng lúc trên 3 chỗ", samples)

            def planning_complete():
                with engine.connect() as conn:
                    statuses = conn.scalars(
                        select(t.request.c.status).where(
                            t.request.c.project_id == project, t.request.c.id.in_(ids)
                        )
                    ).all()
                return len(statuses) == len(ids) and all(status == "waiting_approval" for status in statuses)

            wait_for(planning_complete, 60)
            samples = []
            for _ in range(20):
                ids = submit(1)
                wait_for(planning_complete, 10)
                samples += wait_for(lambda: started(2), 10)  # cả bước đầu và bước kế
            report("outbox → attempt, còn chỗ trống (mục tiêu <2s)", samples)
            worker.terminate()
            worker.wait(timeout=30)
            slow = start(True)
            retry_ids = submit(3)

            def running():
                with engine.connect() as conn:
                    return conn.execute(
                        select(t.attempt.c.request_id, t.attempt.c.stage_run_id).where(
                            t.attempt.c.project_id == project,
                            t.attempt.c.request_id.in_(retry_ids),
                            t.attempt.c.generation == 1,
                            t.attempt.c.ended_at.is_(None),
                            t.attempt.c.worker_id.like(f"%-{slow.pid}-%"),
                        )
                    ).all()

            def three_adapters_running():
                calls = Path(directory) / "calls"
                if not calls.exists():
                    return None
                entered = sum(
                    line.startswith(f"{stage} ") and line.rstrip().endswith(f" {slow.pid}")
                    for line in calls.read_text().splitlines()
                )
                rows = running()
                return rows if entered >= 3 and len(rows) == 3 else None

            rows = wait_for(three_adapters_running, 40)
            killed_at = time.time()
            os.killpg(slow.pid, signal.SIGKILL)
            slow.wait(timeout=10)
            start()

            def retries():
                with engine.connect() as conn:
                    return (
                        conn.execute(
                            select(t.attempt.c.started_at).where(
                                t.attempt.c.project_id == project,
                                t.attempt.c.stage_run_id.in_([row.stage_run_id for row in rows]),
                                t.attempt.c.generation > 1,
                            )
                        )
                        .scalars()
                        .all()
                    )

            retried = wait_for(lambda: value if len(value := retries()) == 3 else None, 80)
            report(
                "SIGKILL → attempt kế (mục tiêu <60s)",
                [value.timestamp() - killed_at for value in retried],
            )
    finally:
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
        engine.dispose()


if __name__ == "__main__":
    main()
