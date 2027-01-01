import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from aegisflow.runtime import worker_container as container
from aegisflow.runtime import worker_temp
from aegisflow.runtime.cleanup import _objects
from aegisflow.runtime.controller import cleanup_run
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import RequestNetwork


@pytest.fixture
def tmp_path():
    root = Path(tempfile.mkdtemp(prefix="wc-", dir="/tmp"))
    try:
        yield root
    finally:
        shutil.rmtree(root)


class Mounts:
    install_id = "test-install"

    def __init__(self, mounts=(), *, failed=False):
        self.mounts = mounts
        self.failed = failed

    def owned(self, kind):
        assert kind == "container"
        return ("box",)

    def run(self, *args):
        assert args == ("inspect", "box")
        if self.failed:
            raise ValueError("inspection_failed")
        return SimpleNamespace(
            stdout=json.dumps(
                [
                    {
                        "Config": {
                            "Labels": {"aegisflow.install": self.install_id, "aegisflow.role": "sandbox"}
                        },
                        "Mounts": [{"Type": "bind", "Source": str(path)} for path in self.mounts],
                    }
                ]
            ).encode()
        )


def test_temporary_root_cleans_only_unmounted_children(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    monkeypatch.setenv("TMPDIR", "/unused")
    root = tmp_path / "tmp"
    root.mkdir()
    stale = root / "stale"
    stale.mkdir()
    (stale / "file").touch()
    live = root / "live"
    live.mkdir()
    (live / "file").touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with worker_temp.temporary_root(tmp_path, Mounts((live / "file",))) as temporary:
        assert temporary == root
        assert root.stat().st_mode & 0o777 == 0o700
        assert root.stat().st_uid == os.getuid()
        assert not stale.exists() and live.exists()
        assert not (root / "link").exists() and (outside / "keep").exists()
        with tempfile.TemporaryDirectory(prefix="visit-") as directory:
            assert Path(directory).parent == root
        assert os.environ["TMPDIR"] == str(root)


def test_temporary_root_refuses_symlink_and_long_socket_path(tmp_path):
    (tmp_path / "tmp").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="worker_tmp_invalid"):
        with worker_temp.temporary_root(tmp_path, Mounts()):
            pass
    (tmp_path / "tmp").unlink()
    with pytest.raises(ValueError, match="worker_tmp_path_long"):
        with worker_temp.temporary_root(tmp_path / ("x" * 90), Mounts()):
            pass


def test_temporary_root_inspection_failure_keeps_everything(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    stale = root / "keep"
    stale.touch()
    with pytest.raises(ValueError, match="inspection_failed"):
        with worker_temp.temporary_root(tmp_path, Mounts(failed=True)):
            pass
    assert stale.exists()


def test_busy_docker_never_stops_the_worker_from_starting(tmp_path, monkeypatch):
    root = tmp_path / "tmp"
    root.mkdir()
    (root / "keep").touch()
    docker = Mounts()

    def busy(kind):
        raise DockerError("docker_timeout")

    monkeypatch.setattr(docker, "owned", busy)
    with worker_temp.temporary_root(tmp_path, docker):
        assert (root / "keep").exists()


def test_missing_docker_is_not_evidence_that_temporary_files_are_unmounted(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    stale = root / "keep"
    stale.touch()
    with worker_temp.temporary_root(tmp_path, None):
        assert stale.exists()


def test_temporary_root_excludes_concurrent_worker(tmp_path):
    with worker_temp.temporary_root(tmp_path, Mounts()):
        with pytest.raises(ValueError, match="worker_already_running"):
            with worker_temp.temporary_root(tmp_path, Mounts()):
                pass


def test_worker_mount_does_not_pin_all_temporary_files(tmp_path):
    docker = Mounts((tmp_path,))
    original = docker.run

    def inspect(*args):
        obj = json.loads(original(*args).stdout)
        obj[0]["Config"]["Labels"]["aegisflow.role"] = "worker"
        return SimpleNamespace(stdout=json.dumps(obj).encode())

    docker.run = inspect
    root = tmp_path / "tmp"
    root.mkdir()
    (root / "stale").touch()
    (root / "mounted").touch()
    docker.mounts = (tmp_path, root / "mounted")
    with worker_temp.temporary_root(tmp_path, docker):
        assert not (root / "stale").exists()
        assert (root / "mounted").exists()


def test_worker_container_is_never_a_runtime_orphan(monkeypatch):
    client = Docker("test-install")

    def run(*args):
        if args[0] != "ps":
            return SimpleNamespace(stdout=b"")
        line = "own-worker\trequest\tattempt"
        if "aegisflow.role" in args[-1]:
            line += "\tworker"
        return SimpleNamespace(stdout=(line + "\n").encode())

    monkeypatch.setattr(client, "run", run)
    assert _objects(client) == []


def test_recovered_run_retires_only_its_login_marker(tmp_path, monkeypatch):
    attempt = "recovered-attempt"
    short = hashlib.sha256(attempt.encode()).hexdigest()[:16]
    account = tmp_path / "runtime/accounts" / ("a" * 32)
    runs = account / "login.runs"
    runs.mkdir(parents=True)
    (runs / short).write_bytes(b"exclusive")
    (runs / ("b" * 16)).write_bytes(b"shared")
    (account / "login.lock").touch(mode=0o600)
    monkeypatch.setattr(RequestNetwork, "sweep_attempt", lambda *_: None)
    cleanup_run(Docker("test-install"), attempt, tmp_path)
    assert not (runs / short).exists()
    assert (runs / ("b" * 16)).exists()


def test_recovered_marker_waits_for_exclusive_login_lock(tmp_path, monkeypatch):
    attempt = "recovered-attempt"
    short = hashlib.sha256(attempt.encode()).hexdigest()[:16]
    account = tmp_path / "runtime/accounts" / ("a" * 32)
    runs = account / "login.runs"
    runs.mkdir(parents=True)
    marker = runs / short
    marker.write_bytes(b"exclusive")
    monkeypatch.setattr(RequestNetwork, "sweep_attempt", lambda *_: None)
    with (account / "login.lock").open("w") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        cleanup_run(Docker("test-install"), attempt, tmp_path)
        assert marker.exists()
    cleanup_run(Docker("test-install"), attempt, tmp_path)
    assert not marker.exists()


def config(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    secret = tmp_path / "database-url"
    secret.write_text("postgresql+psycopg://localhost/aegisflow_test")
    secret.chmod(0o600)
    cli = tmp_path / "fake-cli"
    cli.touch(mode=0o700)
    return {
        "YUCREW_DATA_DIR": str(data),
        "YUCREW_DATABASE_URL_FILE": str(secret),
        "YUCREW_CLAUDE_PATH": str(cli),
    }


def test_launch_uses_owner_socket_group_and_file_secrets(tmp_path, monkeypatch):
    values = config(tmp_path)
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    argv = container.launch_arguments(values, "local-worker", "test-install")
    assert argv[:2] == ("docker", "run")
    for flag, value in (
        ("--network", "host"),
        ("--user", f"{os.getuid()}:{os.getgid()}"),
        ("--group-add", "987"),
        ("--stop-timeout", "60"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
    ):
        assert argv[argv.index(flag) + 1] == value
    assert "--read-only" in argv and "--init" in argv
    assert "aegisflow.install=test-install" in argv and "aegisflow.role=worker" in argv
    assert not any("postgresql" in arg for arg in argv)
    assert not any(arg.startswith("YUCREW_DATABASE_URL=") for arg in argv)
    for key in ("YUCREW_DATA_DIR", "YUCREW_DATABASE_URL_FILE", "YUCREW_CLAUDE_PATH"):
        path = values[key]
        mount = next(arg for arg in argv if arg.startswith(f"type=bind,src={path},"))
        assert f"dst={path}" in mount
        assert mount.endswith(",readonly") == (key != "YUCREW_DATA_DIR")


def test_launcher_mounts_each_browser_font_directory(tmp_path, monkeypatch):
    values = config(tmp_path)
    fonts = (tmp_path / "font-a", tmp_path / "font-b")
    for path in fonts:
        path.mkdir()
    values["YUCREW_BROWSER_FONTS"] = ":".join(map(str, fonts))
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    argv = container.launch_arguments(values, "local-worker", "test-install")
    for path in fonts:
        assert f"type=bind,src={path},dst={path},readonly" in argv


def test_launcher_mounts_codex_tool_host_and_skill_folders(tmp_path, monkeypatch):
    values = config(tmp_path)
    codex, host, skills = tmp_path / "codex", tmp_path / "codex-code-mode-host", tmp_path / "skills"
    codex.touch(mode=0o700)
    skills.mkdir()
    values |= {"YUCREW_CODEX_PATH": str(codex), "YUCREW_SKILL_ROOTS": f"mine={skills}"}
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    host_mount = f"type=bind,src={host},dst={host},readonly"
    argv = container.launch_arguments(values, "local-worker", "test-install")
    assert host_mount not in argv
    assert f"type=bind,src={skills},dst={skills},readonly" in argv
    host.touch(mode=0o700)
    assert host_mount in container.launch_arguments(values, "local-worker", "test-install")


def test_launcher_never_mounts_a_directory_as_provider_cli(tmp_path, monkeypatch):
    values = config(tmp_path)
    values["YUCREW_CLAUDE_PATH"] = values["YUCREW_DATA_DIR"]
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    with pytest.raises(ValueError, match="worker_cli_invalid"):
        container.launch_arguments(values, "local-worker", "test-install")


def test_launcher_refuses_root_data_and_unusable_socket(tmp_path, monkeypatch):
    values = config(tmp_path)
    original = Path.stat

    def root_owner(path, **options):
        info = original(path, **options)
        if path == Path("/"):
            fields = list(info)
            fields[4] = 0
            return os.stat_result(fields)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", root_owner)
        with pytest.raises(ValueError, match="worker_data_root_owned"):
            container.launch_arguments(values | {"YUCREW_DATA_DIR": "/"}, "local-worker", "test")
    monkeypatch.setattr(container, "_SOCKET", tmp_path / "absent-socket")
    with pytest.raises(ValueError, match="worker_socket_unusable"):
        container.launch_arguments(values, "local-worker", "test")


@pytest.mark.parametrize("mode", (0o644, 0o700))
def test_launcher_refuses_wrong_secret_mode(tmp_path, monkeypatch, mode):
    values = config(tmp_path)
    Path(values["YUCREW_DATABASE_URL_FILE"]).chmod(mode)
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    with pytest.raises(ValueError, match="worker_secret_permissions"):
        container.launch_arguments(values, "local-worker", "test")


@pytest.mark.parametrize(
    "change,code",
    [
        ({"YUCREW_DATA_DIR": "/nonexistent-worker-data"}, "worker_data_missing"),
        ({"YUCREW_DATABASE_URL": "inline"}, "worker_config_invalid"),
        ({"DOCKER_HOST": "tcp://other"}, "worker_config_invalid"),
    ],
)
def test_launcher_rejects_invalid_configuration(tmp_path, monkeypatch, change, code):
    values = config(tmp_path) | change
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    with pytest.raises(ValueError, match=code):
        container.launch_arguments(values, "local-worker", "test-install")


def test_image_has_no_tests_or_provider_cli():
    root = Path(__file__).resolve().parents[3]
    image = (root / "deploy/images/backend.Dockerfile").read_text()
    assert "@sha256:" in image and "--locked" in image and "--no-dev" in image
    assert "sha256sum -c" in image
    assert "COPY backend/tests" not in image
    assert (root / ".dockerignore").read_text().splitlines()[0] == "**"
    script = root / "deploy/images/run-worker.sh"
    assert subprocess.run(("sh", "-n", str(script)), capture_output=True).returncode == 0


def test_home_images_package_pinned_runtimes():
    root = Path(__file__).resolve().parents[3]
    backend = (root / "deploy/images/backend.Dockerfile").read_text()
    web = (root / "deploy/images/web.Dockerfile").read_text()
    for dockerfile in (backend, web):
        stages = set()
        for line in dockerfile.splitlines():
            if not line.startswith("FROM "):
                continue
            fields = line.split()
            assert "@sha256:" in fields[1] or fields[1] in stages
            if len(fields) == 4:
                stages.add(fields[3])
    assert "FROM backend AS certify" in backend
    assert "COPY --from=conformance / /opt/aegisflow/backend/tests/" in backend
    assert backend.rstrip().endswith("FROM backend AS runtime")
    assert "postgres:17@sha256:" in backend
    assert all(name in backend for name in ("pg_dump", "pg_restore", "psql"))
    assert "npm ci" in web
    assert "YUCREW_DATA_SOURCE=api" in web
    assert "USER " in web


def test_diagram_image_configuration_reaches_worker(tmp_path, monkeypatch):
    from aegisflow.settings import Settings

    values = config(tmp_path)
    image = "sha256:" + "d" * 64
    values["YUCREW_DIAGRAM_IMAGE"] = image
    monkeypatch.setattr(container, "socket_group", lambda: 987)
    args = container.launch_arguments(values, "local-worker", "test-install")
    assert f"YUCREW_DIAGRAM_IMAGE={image}" in args
    assert Settings.from_env({"YUCREW_DATABASE_URL": "unused", **values}).diagram_image == image
