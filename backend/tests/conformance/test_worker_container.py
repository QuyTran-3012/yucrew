"""S1 Ubuntu: worker thật trong image, stage thật, CLI và model giả."""

import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.context.agent_versions import installed_bundle, save
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from aegisflow.runtime.cleanup import sweep_runtime
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.sandbox import ensure_image
from aegisflow.runtime.worker_container import launch_arguments
from aegisflow.settings import Settings
from tests.api.test_fake_planning import create_and_drain
from tests.orchestration.conftest import *  # noqa: F403
from tests.runtime import routed_lab
from tests.runtime.routed_lab import make_lab  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401

ROOT = Path(__file__).resolve().parents[3]


def wait_for(predicate, timeout=120):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "worker_condition_timeout"
        time.sleep(0.1)


def remove_owned(docker):
    """Docker chậm không được để sót worker: nó sẽ giành stage của bài kiểm sau trên cùng database."""
    commands = {
        "container": ("rm", "-f", "-v"),
        "network": ("network", "rm"),
        "volume": ("volume", "rm"),
        "image": ("image", "rm", "-f"),
    }

    def owned(kind):
        if kind != "image":
            return docker.owned(kind)
        label = f"label=aegisflow.install={docker.install_id}"
        return tuple(
            dict.fromkeys(docker.run("image", "ls", "-q", "--filter", label).stdout.decode().split())
        )

    failure = None
    for _ in range(5):
        failure = None
        for kind, command in commands.items():
            try:
                for identifier in owned(kind):
                    docker.run(*command, identifier, timeout=60)
            except DockerError as error:
                failure = error
        if failure is None:
            return
        time.sleep(2)
    assert failure is not None
    raise failure


@pytest.fixture(scope="module")
def worker_image():
    docker = Docker("s1-image-" + uuid4().hex)
    tag = "aegisflow-worker:" + docker.install_id
    try:
        result = docker.run(
            "buildx",
            "build",
            "--load",
            "--pull=false",
            "--target",
            "runtime",
            "--build-arg",
            f"INSTALL_ID={docker.install_id}",
            *docker.labels(role="worker-image"),
            "--tag",
            tag,
            "--file",
            "deploy/images/backend.Dockerfile",
            ".",
            timeout=600,
            check=False,
        )
        assert result.returncode == 0, result.stderr[-2000:].decode(errors="replace")
        docker.run(
            "run",
            "--rm",
            *docker.labels(role="image-check"),
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "python",
            tag,
            "-c",
            "import importlib.util,pathlib,shutil,subprocess; "
            "assert all(importlib.util.find_spec(m) is None for m in ('pytest','ruff','pyright')); "
            "assert not pathlib.Path('/opt/aegisflow/backend/tests').exists(); "
            "assert not pathlib.Path('/opt/aegisflow/backend/aegisflow/testing').exists(); "
            "assert all(shutil.which(m) is None for m in ('claude','codex')); "
            "assert b'28.0.4' in subprocess.check_output(('docker','--version')); "
            "from aegisflow.bootstrap.templates import load_templates; "
            "from aegisflow.quality.checks_config import load_checks; "
            "from aegisflow.context.agent_versions import installed_bundle; "
            "from aegisflow.settings import Settings; "
            "root=pathlib.Path('/opt/aegisflow'); "
            "load_templates(root); load_checks(root); "
            "installed_bundle(root,Settings(database_url='unused',data_dir=pathlib.Path('/unused')))",
        )
        yield tag
    finally:
        remove_owned(docker)


@pytest.fixture
def docker():
    client = Docker("s1-" + uuid4().hex)
    client.run("info", timeout=10)
    try:
        yield client
    finally:
        remove_owned(client)


@pytest.fixture
def image(docker):
    return ensure_image(docker)


@pytest.fixture
def session_root():
    root = Path(tempfile.mkdtemp(prefix=".af-s1-", dir=Path.home().resolve()))
    root.chmod(0o700)
    try:
        yield root
    finally:
        shutil.rmtree(root)


@pytest.mark.parametrize("ending", ("complete", "stop", "kill"))
def test_container_worker_stage_and_restart(
    ending,
    worker_image,
    docker,
    image,
    engine,
    db,
    database_url,
    client,
    signed_in,
    member_project,
    bind_repository,
    session_root,
    make_lab,  # noqa: F811
    monkeypatch,
):
    data = session_root
    assert data.is_absolute()
    assert not any(data.is_relative_to(path) for path in (Path("/data"), Path("/tmp")))
    binary_path = data / "cli"
    shutil.copyfile(Path(__file__).with_name("worker-fake-cli.py"), binary_path)
    binary_path.chmod(0o700)
    binary = BinaryIdentity(
        path=str(binary_path), version="2.1.332", sha256=hashlib.sha256(binary_path.read_bytes()).hexdigest()
    )
    monkeypatch.setattr(routed_lab, "real_binary", lambda _: binary)
    ctx = routed_lab.prepare_routed(
        member_project,
        bind_repository,
        engine,
        data,
        monkeypatch,
        docker,
        make_lab,
    )
    shutil.move(ctx.lab.data / "runtime", data / "runtime")
    (data / "runtime/install-id").write_text(docker.install_id)
    account = data / "runtime/accounts" / ctx.lab.account
    (account / "token").unlink()
    login = account / "login"
    login.mkdir(mode=0o700)
    (login / ".credentials.json").write_text("fake-" + uuid4().hex)
    (login / ".credentials.json").chmod(0o600)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == ctx.lab.account)
            .values(kind="claude_login", auth_style=None)
        )
        for model in ("claude-haiku-5-5", "claude-sonnet-5-6"):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=ctx.lab.account,
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=datetime.now(UTC),
                )
            )
    calls = [
        ["write_file", {"path": "README.md", "content": "implemented\n"}],
        [
            "submit_output",
            {
                "name": "handoff",
                "content": json.dumps(
                    {
                        "decisions": [],
                        "open_questions": [],
                        "tests_added": [],
                    }
                ),
            },
        ],
    ]
    ctx.lab.stub(SCRIPTS=json.dumps({"": calls}), STALL="1")
    (data / "probe-config.json").write_text(json.dumps({"network": ctx.lab.network_name}))
    probe = data / "worker-probe.py"
    shutil.copyfile(Path(__file__).with_name("worker-container-probe.py"), probe)
    secret = data / "database-url"
    secret.write_text(database_url)
    secret.chmod(0o600)
    (data / "key").chmod(0o600)
    values = {
        "YUCREW_DATA_DIR": str(data),
        "YUCREW_DATABASE_URL_FILE": str(secret),
        "YUCREW_CLAUDE_PATH": str(binary_path),
        "YUCREW_KEY_FILE": str(data / "key"),
        "YUCREW_EXECUTION": "claude",
    }
    command = launch_arguments(values, worker_image, docker.install_id)
    foreign = Docker("s1-foreign-" + uuid4().hex)
    worker = None

    def seed():
        store = BlobStore(data)
        request = create_and_drain(client, signed_in, engine, store, ctx.project, drain=False)
        # API thật ghim phiên bản lúc tạo; client thử thì không.
        bundle = installed_bundle(
            ROOT, Settings(database_url="unused", data_dir=data, execution="claude", claude_path=binary_path)
        )
        with engine.begin() as conn:
            save(conn, bundle, "installed", bundle.version)
            request = conn.execute(
                update(t.request)
                .where(t.request.c.id == request.id)
                .values(agent_version=bundle.version)
                .returning(t.request)
            ).one()
        # Chỉ chuẩn bị request mới; job phục hồi của request trước vẫn để worker đối soát.
        for _ in routed_lab.REGISTRY.workflows[request.workflow].planning:
            relay(engine, routed_lab.REGISTRY)
            with engine.connect() as conn:
                queued = conn.execute(
                    select(t.stage_run).where(
                        t.stage_run.c.request_id == request.id,
                        t.stage_run.c.status == "queued",
                    )
                ).one_or_none()
            if queued is None:
                break
            assert (
                run_stage(
                    engine,
                    store,
                    FakeAdapter(routed_lab.REGISTRY),
                    routed_lab.REGISTRY,
                    EnginePolicy(subject_version=request.agent_version),
                    ctx.project,
                    queued.id,
                    "test-planning",
                )
                == "accepted"
            )
        with engine.connect() as conn:
            gate = conn.execute(select(t.gate).where(t.gate.c.request_id == request.id)).one()
        response = client.post(
            f"/api/v1/projects/{ctx.project}/requests/{request.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": gate.kind,
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
        )
        assert response.status_code == 200
        relay(engine, routed_lab.REGISTRY)
        return request.id

    def runtime(request, attempt_id=None):
        statement = (
            select(t.runtime_attempt)
            .join(
                t.attempt,
                (t.attempt.c.project_id == t.runtime_attempt.c.project_id)
                & (t.attempt.c.id == t.runtime_attempt.c.attempt_id),
            )
            .where(t.attempt.c.request_id == request)
        )
        if attempt_id is not None:
            statement = statement.where(t.runtime_attempt.c.attempt_id == attempt_id)
        with engine.connect() as conn:
            return conn.execute(statement).mappings().first()

    def succeeded(request):
        with engine.connect() as conn:
            return conn.execute(
                select(t.artifact).where(
                    t.artifact.c.request_id == request,
                    t.artifact.c.kind == "diff",
                )
            ).first()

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
