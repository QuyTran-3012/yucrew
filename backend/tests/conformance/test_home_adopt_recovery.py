"""Kill lệnh thật ở từng pha, kiểm nguồn và đường quay về bằng dữ liệu giả."""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from tests.conformance.test_home_adopt import ROOT, make_old_installation
from tests.conformance.test_home_compose import Home, docker

PHASES = (
    "preparing",
    "building",
    "database",
    "preflight",
    "dump",
    "restore",
    "migrate",
    "copy",
    "keys",
    "restored",
    "starting",
    "doctor",
    "done",
)


def stable_dump(source):
    value = docker("exec", source, "pg_dump", "-U", "aegisflow", "-d", "aegisflow_test", "--inserts")
    return hashlib.sha256(
        "\n".join(
            line for line in value.splitlines() if not line.startswith(("\\restrict", "\\unrestrict"))
        ).encode()
    ).hexdigest()


def tree_digest(root):
    result = {}
    for path in (root, *root.rglob("*")):
        info = path.lstat()
        value = (
            os.readlink(path)
            if path.is_symlink()
            else (hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
        )
        result[str(path.relative_to(root))] = (
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_mtime_ns,
            value,
        )
    return result


@pytest.fixture(scope="module")
def recovery_installation():
    source = make_old_installation()
    try:
        yield next(source)
    finally:
        source.close()


@pytest.fixture
def recovered_installation(recovery_installation):
    import shutil

    old, install, *_ = recovery_installation
    try:
        yield recovery_installation
    finally:
        # Giữ image có cùng nhãn để pha kế dùng cache, chỉ dọn đúng bản thử.
        for kind, removal in (("container", ("rm", "-f")), ("network", ("network", "rm"))):
            options = ("--all",) if kind == "container" else ()
            identifiers = docker(
                kind, "ls", *options, "-q", "--filter", f"label=aegisflow.install={install.name}"
            )
            for identifier in set(identifiers.split()):
                docker(*removal, identifier)
        if install.home.exists():
            shutil.rmtree(install.home)


def assert_no_secrets(install, values, transcript):
    identifiers = []
    for owner in (install.name, install.name + "-source"):
        identifiers.extend(
            docker(
                "container", "ls", "--all", "--quiet", "--filter", f"label=aegisflow.install={owner}"
            ).split()
        )
    samples = [transcript]
    for identifier in identifiers:
        samples.extend((docker("inspect", identifier), docker("logs", identifier)))
    assert not any(value in sample for sample in samples for value in values), "adopt_secret_leaked"


def harness(tmp_path, install, phase):
    import shutil

    binary = shutil.which("docker")
    assert binary is not None
    probe = tmp_path / "probe.py"
    probe.write_text("""import os, signal, sys
from aegisflow.admin import adopt
phase = sys.argv.pop(1)
original = adopt.mark
def mark(home, current):
    original(home, current)
    if current == phase:
        os.kill(os.getpid(), signal.SIGSTOP)
adopt.mark = mark
adopt.main()
""")
    shell = tmp_path / "shell"
    shell.write_text("""set -o functrace
trap 'if [[ ${FUNCNAME[0]:-} == adopt_mark && ${1:-} == "$ADOPT_TEST_PHASE" ]]; then
    kill -STOP "$BASHPID"
fi' RETURN
""")
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    command = wrapper / "docker"
    command.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
args = sys.argv[1:]
if args[:1] == ["build"]:
    kind = "backend" if "backend.Dockerfile" in args[args.index("--file") + 1] else "web"
    base = os.environ.get("YUCREW_ADOPT_TEST_" + kind.upper() + "_BASE")
    if base:
        metadata = subprocess.run([{binary!r}, "image", "inspect", base],
            capture_output=True, text=True, check=True)
        owner = json.loads(metadata.stdout)[0]["Config"]["Labels"].get("aegisflow.install")
        if owner != os.environ.get("YUCREW_ADOPT_TEST_BASE_INSTALL"):
            raise SystemExit("foreign_test_image")
        tag = args[args.index("--tag") + 1]
        label = "aegisflow.install=" + os.environ["YUCREW_INSTALL"]
        result = subprocess.run([{binary!r}, "build", "--network=none", "--pull=false",
            "--label", label, "--tag", tag, "-"], input="FROM " + base + "\\n", text=True)
        raise SystemExit(result.returncode)
if "run" in args:
    args = [arg for arg in args if arg != "--rm"]
if "aegisflow.admin.adopt" in args:
    index = args.index("--entrypoint") + 2
    args[index:index] = ["--mount", "type=bind,src={probe},dst=/adopt-probe.py,readonly"]
    index = args.index("-m")
    args[index:index+2] = ["/adopt-probe.py", os.environ["ADOPT_TEST_PHASE"]]
os.execv({binary!r}, [{binary!r}, *args])
""")
    command.chmod(0o700)
    return dict(
        install.env,
        PATH=str(wrapper) + os.pathsep + os.environ["PATH"],
        BASH_ENV=str(shell),
        ADOPT_TEST_PHASE=phase,
    )


@pytest.mark.parametrize("phase", PHASES)
def test_killed_phase_can_restart_preserving_signin_and_roll_back(recovered_installation, tmp_path, phase):
    from sqlalchemy import create_engine, text

    old, install, engine, source, *_ = recovered_installation
    before_tree, before_dump = tree_digest(old), stable_dump(source)
    secrets = tuple(
        (old / name).read_text().strip()
        for name in (
            "secrets/key",
            "secrets/db-password",
            "secrets/owner-recovery",
            "github-token",
        )
    )
    env = harness(tmp_path, install, phase)
    transcript = tmp_path / "transcript"
    with transcript.open("w+") as output:
        process = subprocess.Popen(
            (str(ROOT / "yucrew"), "adopt", str(old)),
            env=env,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 900
            while True:
                state = install.home / "adopt-state"
                if state.exists() and state.read_text().strip() == phase:
                    break
                assert process.poll() is None, "adopt_exited_before_phase"
                assert time.monotonic() < deadline, "adopt_phase_timeout"
                time.sleep(0.01)
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        output.seek(0)
        screen = output.read()
    assert tree_digest(old) == before_tree, "source_files_changed"
    assert_no_secrets(install, secrets, screen)
    # Giải phóng khóa snapshot của helper bị bỏ lại trước khi khởi động nguồn.
    helpers = docker(
        "container",
        "ls",
        "--all",
        "--quiet",
        "--filter",
        f"label=aegisflow.install={install.name}",
        "--filter",
        "label=aegisflow.role=adopt",
    ).split()
    for identifier in helpers:
        docker("stop", "--timeout", "0", identifier)
    engine.dispose()
    docker("restart", source)
    deadline = time.monotonic() + 20
    while True:
        try:
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT count(*) FROM project")) == 1
            break
        except Exception:
            assert time.monotonic() < deadline, "old_database_did_not_restart"
            time.sleep(0.1)
    assert stable_dump(source) == before_dump, "old_dump_changed_after_kill"
    retry_env = dict(env, ADOPT_TEST_PHASE="finished")
    result = subprocess.run(
        (str(ROOT / "yucrew"), "adopt", str(old), "--again"),
        env=retry_env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, "adopt_again_failed"
    assert "Quay lại:" in result.stdout, "adopt_again_missing_rollback_instructions"
    if phase != "done":
        assert 'signin.restored: "Fixture CLI account"' not in result.stdout
    assert (install.home / "data/runtime/accounts" / ("f" * 32) / "login/.credentials.json").is_file()

    assert (install.home / "adopt-state").read_text().strip() == "done"
    from aegisflow.admin.adopt import verify_blobs

    verify_blobs(old / "data", install.home / "data")
    copied_key = (install.home / "secrets/key").read_bytes() == (old / "secrets/key").read_bytes()
    assert copied_key, "installation_key_changed"
    fresh_password = (install.home / "secrets/db-password").read_text().strip() != secrets[1]
    assert fresh_password, "database_password_reused"
    target = create_engine((install.home / "secrets/database-url").read_text().strip())
    try:
        with target.connect() as connection:
            assert connection.scalar(text("SELECT paused FROM service_state")) is True
            assert connection.scalar(text("SELECT count(*) FROM project")) == 1
            assert connection.scalar(text("SELECT needs_signin_code FROM runtime_account")) is None
            assert connection.scalar(text("SELECT clone_path FROM repository_binding")) == str(
                install.home / "data/clones/repository"
            )
    finally:
        target.dispose()
    # Dùng CA thật của bản mới, không bỏ kiểm chứng HTTPS.
    page = object.__new__(Home)
    page.root, page.console = install.home, int(install.env["YUCREW_CONSOLE_PORT"])
    status, body = page.get("/login")
    assert status == 200 and "<html" in body
    status, body = page.get("/api/v1/session")
    assert status == 401 and json.loads(body)["code"] == "unauthorized"
    rows = json.loads(
        docker(
            "inspect",
            *docker(
                "container", "ls", "--quiet", "--filter", f"label=aegisflow.install={install.name}"
            ).split(),
        )
    )
    for service, variable, key in (
        ("proxy", "YUCREW_CONSOLE_PORT", "CONSOLE"),
        ("proxy", "YUCREW_PREVIEW_PORT", "PREVIEW"),
        ("api", "YUCREW_BIND_PORT", "API"),
        ("web", "PORT", "WEB"),
    ):
        row = next(
            row for row in rows if row["Config"]["Labels"].get("com.docker.compose.service") == service
        )
        assert row["HostConfig"]["NetworkMode"] == "host"
        assert variable + "=" + install.env[f"YUCREW_{key}_PORT"] in row["Config"]["Env"]
    new_secrets = secrets + tuple(
        (install.home / "secrets" / name).read_text().strip()
        for name in ("db-password", "key", "owner-recovery")
    )
    assert_no_secrets(install, new_secrets, result.stdout + result.stderr)
    stopped = install.run("stop")
    assert_no_secrets(install, new_secrets, stopped.stdout + stopped.stderr)
    engine.dispose()
    docker("restart", source)
    deadline = time.monotonic() + 20
    while True:
        try:
            assert stable_dump(source) == before_dump, "rollback_dump_changed"
            break
        except AssertionError:
            assert time.monotonic() < deadline, "rollback_database_timeout"
            time.sleep(0.1)
    assert tree_digest(old) == before_tree, "rollback_files_changed"
