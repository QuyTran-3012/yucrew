"""S1 Ubuntu: worker thật trong image, stage thật, CLI và model giả."""

import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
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
from aegisflow.runtime import worker_container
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
        "image": ("image", "rm", "-f", "--no-prune"),
    }

    def owned(kind):
        if kind != "image":
            return docker.owned(kind)
        label = f"label=aegisflow.install={docker.install_id}"
        return tuple(
            dict.fromkeys(docker.run("image", "ls", "-a", "-q", "--filter", label).stdout.decode().split())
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
        cached = os.environ.get("YUCREW_TEST_WORKER_BASE_IMAGE")
        if cached is None:
            # Image chứng nhận mang cùng nhãn nhưng có bộ kiểm và pytest, không dùng làm nền được.
            available = (
                docker.run(
                    "image",
                    "ls",
                    "-q",
                    "--no-trunc",
                    "--filter",
                    "label=aegisflow.role=worker-image",
                    "--filter",
                    "reference=aegisflow-backend",
                    "--filter",
                    "reference=aegisflow-worker",
                )
                .stdout.decode()
                .split()
            )
            assert available, "worker_cached_image_required"
            cached = available[0]
        if cached:
            base = docker.run("image", "inspect", "--format", "{{.Id}}", cached).stdout.decode().strip()
            digest = (
                docker.run(
                    "run",
                    "--rm",
                    *docker.labels(role="lock-check"),
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--entrypoint",
                    "python",
                    base,
                    "-c",
                    "import hashlib,pathlib; print(hashlib.sha256("
                    "pathlib.Path('/opt/aegisflow/backend/uv.lock').read_bytes()).hexdigest())",
                    timeout=60,
                )
                .stdout.decode()
                .strip()
            )
            assert digest == hashlib.sha256((ROOT / "backend/uv.lock").read_bytes()).hexdigest(), (
                "worker_cached_dependencies_stale"
            )
            # Dùng lớp thư viện có sẵn, chép đúng nguồn hiện tại, không cài hay tải gì.
            sources = (
                ("backend/aegisflow", "backend/aegisflow"),
                ("workflows", "workflows"),
                ("config", "config"),
                ("prompts/stages", "prompts/stages"),
                ("skills/builtin", "skills/builtin"),
                ("library", "library"),
                ("deploy/runtime", "deploy/runtime"),
                ("deploy/vendor", "deploy/vendor"),
                ("deploy/images/home-admin.py", "deploy/home-admin.py"),
            )
            definition = (
                f"FROM {base}\nLABEL aegisflow.install={docker.install_id} aegisflow.role=worker-image\n"
                "USER root\nWORKDIR /opt/aegisflow\n"
                + "".join(f"COPY {source} {target}\n" for source, target in sources)
                + "RUN chmod -R a+rX backend/aegisflow workflows config prompts skills library deploy\n"
                "USER 10001:10001\n"
            )
            result = docker.run(
                "build",
                "--network",
                "none",
                "--pull=false",
                *docker.labels(role="worker-image"),
                "--tag",
                tag,
                "--file",
                "-",
                ".",
                stdin=definition.encode(),
                timeout=180,
                check=False,
            )
            assert result.returncode == 0, "worker_image_build_failed"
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


@pytest.fixture
def worker_network_policy():
    return False


@pytest.fixture
def worker_socket_group(docker, image):
    # Socket trong sandbox có thể hiện GID 65534; Compose dùng GID thật của host.
    result = docker.run(
        "run",
        "--rm",
        *docker.labels(role="socket-metadata"),
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "10001:10001",
        "--mount",
        "type=bind,src=/var/run/docker.sock,dst=/run/socket,readonly",
        image,
        "python",
        "-c",
        "import os; print(os.stat('/run/socket').st_gid)",
    )
    return int(result.stdout)


@pytest.fixture
def worker_case(
    worker_image,
    docker,
    image,
    engine,
    db,
    database_url,
    client,
    signed_in,
    worker_network_policy,
    worker_socket_group,
    member_project,
    bind_repository,
    session_root,
    make_lab,  # noqa: F811
    monkeypatch,
):
    data = session_root
    assert data.is_absolute()
    assert not data.is_relative_to(Path("/data"))
    if not worker_network_policy:
        assert not data.is_relative_to(Path("/tmp"))
    binary_path = data / "cli"
    shutil.copyfile(Path(__file__).with_name("worker-fake-cli.py"), binary_path)
    if worker_network_policy:
        # Giữ một stage cho toàn bộ đối chứng tuần tự, không thay timeout sản phẩm.
        binary_path.write_text(binary_path.read_text().replace("timeout=180", "timeout=1800"))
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
    model = ctx.lab.stub(SCRIPTS=json.dumps({"": calls}), STALL="1")
    (data / "probe-config.json").write_text(
        json.dumps({"network": ctx.lab.network_name, "model": model, "isolation": worker_network_policy})
    )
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
    if worker_socket_group is not None:
        monkeypatch.setattr(worker_container, "socket_group", lambda: worker_socket_group)
    command = launch_arguments(values, worker_image, docker.install_id)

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

    return SimpleNamespace(
        data=data,
        ctx=ctx,
        account=account,
        login=login,
        values=values,
        probe=probe,
        command=command,
        seed=seed,
        runtime=runtime,
        succeeded=succeeded,
    )
