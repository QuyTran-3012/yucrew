"""S1 Ubuntu: worker thật trong image, stage thật, CLI và model giả."""

import json
import os
import time
from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.runtime.cleanup import sweep_runtime
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.worker_container import launch_arguments
from tests.conformance.worker_stage import *  # noqa: F403
from tests.conformance.worker_stage import remove_owned, wait_for


@pytest.mark.parametrize("ending", ("complete", "stop", "kill"))
def test_container_worker_stage_and_restart(ending, worker_case, worker_image, docker, engine):
    case = worker_case
    data, ctx, account, login = case.data, case.ctx, case.account, case.login
    values, probe, command = case.values, case.probe, case.command
    seed, runtime, succeeded = case.seed, case.runtime, case.succeeded
    foreign = Docker("s1-foreign-" + uuid4().hex)
    worker = None

    def inspect(identifier):
        return json.loads(docker.run("inspect", identifier).stdout)[0]

    def stage_gone(row):
        assert row["extinction"] == "confirmed" and row["closed_at"] is not None
        assert not docker.owned("container", attempt=row["attempt_id"])
        assert not docker.owned("network", attempt=row["attempt_id"])
        assert not (account / "login.runs" / row["container_name"]).exists()

    try:
        # Container mốc của nhãn khác, không tranh database thử.
        sentinel_id = (
            foreign.run(
                "run",
                "-d",
                *foreign.labels(role="worker"),
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "python",
                worker_image,
                "-c",
                "import time;time.sleep(600)",
            )
            .stdout.decode()
            .strip()
        )
        request = seed()
        worker = (
            docker.run(
                *command[1:-1],
                "--mount",
                f"type=bind,src={probe},dst={probe},readonly",
                "--entrypoint",
                "python",
                worker_image,
                str(probe),
            )
            .stdout.decode()
            .strip()
        )
        info = inspect(worker)
        assert info["HostConfig"]["NetworkMode"] == "host"
        assert info["HostConfig"]["ReadonlyRootfs"] and info["Config"]["StopTimeout"] == 60
        assert str(os.getuid()) in info["Config"]["User"]
        assert "ALL" in info["HostConfig"]["CapDrop"]
        assert "no-new-privileges" in info["HostConfig"]["SecurityOpt"]
        assert not any(value.startswith("YUCREW_DATABASE_URL=") for value in info["Config"]["Env"])
        wait_for(lambda: runtime(request) is not None)
        row = runtime(request)
        assert row is not None
        first_attempt = row["attempt_id"]
        wait_for(lambda: (ctx.lab.root / "turn-two").exists())
        foreign_box = (
            foreign.run(
                "run",
                "-d",
                *foreign.labels(role="sandbox", attempt=row["attempt_id"], request=request),
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--entrypoint",
                "python",
                worker_image,
                "-c",
                "import time;time.sleep(600)",
            )
            .stdout.decode()
            .strip()
        )
        boxes = docker.owned("container", attempt=row["attempt_id"], role="sandbox")
        assert len(boxes) == 1
        # Cả đường dẫn thật lẫn đích chuẩn đều không được lộ trong hộp agent.
        checks = (
            "import pathlib,socket,sys; "
            "assert not any(pathlib.Path(p).exists() for p in sys.argv[1:]); "
            "s=socket.socket();s.settimeout(.3); "
            "assert s.connect_ex(('127.0.0.1',5438)) != 0"
        )
        docker.run(
            "exec",
            boxes[0],
            "python",
            "-c",
            checks,
            "/var/run/docker.sock",
            str(data),
            str(login),
            "/login",
        )
        mounts = inspect(boxes[0])["Mounts"]
        assert all(mount["Type"] != "bind" for mount in mounts)
        if ending == "complete":
            (ctx.lab.root / "release").touch()
            wait_for(lambda: succeeded(request) is not None)
        sweep_runtime(engine, docker, data)
        assert inspect(worker)["State"]["Running"]
        assert sentinel_id not in docker.owned("container")
        started = time.monotonic()
        docker.run("kill" if ending == "kill" else "stop", worker, timeout=75)
        assert time.monotonic() - started < 65
        if ending != "kill":
            row = runtime(request, first_attempt)
            assert row is not None
            stage_gone(row)
            assert inspect(worker)["State"]["ExitCode"] == 0
        (ctx.lab.root / "release").touch()
        (data / "tmp/stale").touch()
        docker.run("start", worker)
        wait_for(lambda: not (data / "tmp/stale").exists())
        wait_for(lambda: (runtime(request, first_attempt) or {}).get("closed_at") is not None)
        row = runtime(request, first_attempt)
        assert row is not None
        stage_gone(row)
        assert inspect(sentinel_id)["State"]["Running"]
        assert inspect(foreign_box)["State"]["Running"]
        docker.run("stop", worker, timeout=75)
        next_request = seed()
        docker.run("start", worker)
        wait_for(lambda: succeeded(next_request) is not None)
        artifact = succeeded(next_request)
        assert artifact is not None
        with BlobStore(data).open(artifact.blob_sha256) as blob:
            assert b"+implemented" in blob.read()
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.context_manifest.c.status).where(
                        t.context_manifest.c.attempt_id == artifact.attempt_id,
                    )
                )
                == "compiled"
            )
            assert (
                conn.scalar(
                    select(t.reservation.c.status).where(
                        t.reservation.c.attempt_id == artifact.attempt_id,
                        t.reservation.c.parent_id.is_(None),
                    )
                )
                == "settled"
            )
        docker.run("stop", worker, timeout=75)
        assert inspect(worker)["State"]["ExitCode"] == 0
        assert (data / "runtime/install-id").read_text() == docker.install_id
        docker.run("rm", worker)
        worker = None
        # Kiểm cả entrypoint nguyên bản; không cho lượt thừa gọi nhà cung cấp thật.
        smoke = launch_arguments(values | {"YUCREW_EXECUTION": "simulated"}, worker_image, docker.install_id)
        with engine.connect() as conn:
            before = set(conn.scalars(select(t.worker_heartbeat.c.worker_id)))
        worker = docker.run(*smoke[1:]).stdout.decode().strip()

        def ready():
            assert inspect(worker)["State"]["Running"]
            with engine.connect() as conn:
                return bool(set(conn.scalars(select(t.worker_heartbeat.c.worker_id))) - before)

        wait_for(ready)
        docker.run("stop", worker, timeout=75)
        assert inspect(worker)["State"]["ExitCode"] == 0
    finally:
        try:
            remove_owned(docker)
        finally:
            remove_owned(foreign)
