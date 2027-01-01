import time
import tracemalloc
from pathlib import Path

import pytest
from pydantic import ValidationError

from aegisflow.runtime.docker import DockerError
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec


def test_spec_is_pure_and_restrictive():
    grant = Grant(
        install_id="test",
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    snapshot = Snapshot(volume="snapshot", tree_digest="a" * 64)
    spec = build_spec(grant, snapshot, Limits(), image="sha256:" + "b" * 64)
    args = spec.argv()
    assert spec == build_spec(grant, snapshot, Limits(), image="sha256:" + "b" * 64)
    for flag, value in (
        ("--user", "10001:10001"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
        ("--network", "none"),
        ("--cpus", "4"),
        ("--memory", str(8 * 1024**3)),
        ("--memory-swap", str(8 * 1024**3)),
        ("--pids-limit", "512"),
    ):
        assert args[args.index(flag) + 1] == value
    assert "--read-only" in args
    assert any(value.startswith("/tmp:") and "size=" in value for value in args)
    assert "fsize=20000000000:20000000000" in args and "core=0:0" in args
    assert "type=volume,src=snapshot,dst=/workspace,readonly" in args
    assert any("dst=/build" in value for value in args)
    assert all(
        f"aegisflow.{key}={value}" in args
        for key, value in (
            ("install", "test"),
            ("attempt", "attempt"),
            ("request", "request"),
            ("role", "sandbox"),
        )
    )
    rendered = " ".join(args)
    assert all(value not in rendered for value in ("docker.sock", "HOME", str(Path.cwd()), "type=bind"))
    writable = build_spec(grant.model_copy(update={"writable": True}), snapshot, Limits(), image=spec.image)
    assert "type=volume,src=snapshot,dst=/workspace" in writable.argv()

    def without_mounts(values):
        return tuple(
            value
            for i, value in enumerate(values)
            if value != "--mount" and (i == 0 or values[i - 1] != "--mount")
        )

    assert without_mounts(args) == without_mounts(writable.argv())
    assert build_spec(grant, snapshot, Limits(), image=spec.image, network="private").network == "private"
    with pytest.raises(ValidationError):
        Snapshot(volume="/host/path", tree_digest="a" * 64)


def test_isolation_and_files(sandbox_factory):
    box = sandbox_factory()
    result = box.run(
        (
            "python",
            "-c",
            """import os,pathlib
assert os.getuid()==10001
assert int(next(l.split()[1] for l in pathlib.Path('/proc/self/status').read_text().splitlines()
                if l.startswith('CapEff:')),16)==0
assert os.listdir('/sys/class/net')==['lo']
assert not pathlib.Path('/var/run/docker.sock').exists()
for path in ['/forbidden','/workspace/forbidden']:
 try: pathlib.Path(path).write_text('x')
 except OSError: pass
 else: raise AssertionError('write allowed')
""",
        ),
        5,
    )
    assert result.exit_code == 0, result.stderr
    assert box.write_file("/build/test", "hello").exit_code == 0
    assert box.read_file("/build/test").stdout == "hello"
    assert box.write_file("/workspace/test", "hello").exit_code != 0
    writable = sandbox_factory(writable=True)
    assert writable.write_file("/workspace/test", "hello").exit_code == 0
    assert writable.read_file("/workspace/test").stdout == "hello"


def test_late_sandbox_creation_is_removed(docker, image, monkeypatch):
    import subprocess
    import threading
    from uuid import uuid4

    from aegisflow.runtime import docker as module

    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    volume = (
        docker.run("volume", "create", *docker.labels(role="snapshot"), "late-" + uuid4().hex)
        .stdout.decode()
        .strip()
    )
    original = module.capture
    delayed = []

    def capture(argv, *args, **kwargs):
        if argv[1] in ("create", "run") and not delayed:
            delayed.append(
                threading.Thread(target=lambda: (time.sleep(0.3), original(argv, *args, **kwargs)))
            )
            delayed[0].start()
            return subprocess.CompletedProcess(argv, -9, b"", b""), False, True
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(module, "capture", capture)
    try:
        with pytest.raises(DockerError, match="docker_timeout"):
            Sandbox.start(
                docker,
                build_spec(grant, Snapshot(volume=volume, tree_digest="a" * 64), Limits(), image=image),
            )
        delayed[0].join()
        assert docker.owned("container", attempt=grant.attempt_id) == ()
    finally:
        docker.run("volume", "rm", volume)


@pytest.mark.parametrize("mode", ("memory", "pids", "fsize"))
def test_resource_overrun_is_contained(sandbox_factory, mode):
    box = sandbox_factory(limits=Limits(memory_bytes=64 * 1024**2, pids=16, disk_bytes=1024**2))
    other = sandbox_factory()
    programs = {
        "memory": "x=bytearray(200*1024**2)",
        "pids": "import os,time\nfor _ in range(24):\n if os.fork()==0:\n"
        "  os.close(0); os.close(1); os.close(2); time.sleep(1); os._exit(0)\n"
        "while True:\n try: os.wait()\n except ChildProcessError: break",
        "fsize": "open('/build/big','wb').write(b'x'*(2*1024**2))",
    }
    result = box.run(("python", "-c", programs[mode]), 4)
    assert result.exit_code is not None and result.exit_code != 0
    assert not result.timed_out
    assert box.survivors() == ()
    assert other.run(("true",), 3).exit_code == 0


@pytest.mark.parametrize("timeout", (False, True))
def test_double_fork_has_no_survivor(sandbox_factory, timeout):
    box = sandbox_factory()
    code = """import os,time
pid=os.fork()
if pid==0:
 os.setsid()
 if os.fork()==0:
  os.close(1); os.close(2)
  time.sleep(30)
 os._exit(0)
os.waitpid(pid,0)
""" + ("time.sleep(30)" if timeout else "")
    result = box.run(("python", "-c", code), 0.4 if timeout else 3)
    assert result.timed_out is timeout
    assert result.exit_code is None if timeout else result.exit_code == 0
    assert box.survivors() == ()
    assert box.run(("true",), 3).exit_code == 0


def test_large_output_is_drained_with_bounded_memory(sandbox_factory):
    box = sandbox_factory()
    tracemalloc.start()
    try:
        result = box.run(
            (
                "python",
                "-c",
                "import os\nfor _ in range(1600):\n"
                " os.write(1,b'x'*65536); os.write(2,b'y'*65536)\nraise SystemExit(7)",
            ),
            15,
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.exit_code == 7 and not result.timed_out
    assert len(result.stdout.encode()) <= 1024**2 and len(result.stderr.encode()) <= 1024**2
    assert result.stdout.startswith("xxx") and result.stderr.startswith("yyy")
    assert result.truncated
    assert peak < 50 * 1024**2


def test_external_removal_and_close(docker, sandbox_factory):
    box = sandbox_factory()
    snapshots = docker.owned("volume", role="snapshot")
    assert box.container in docker.owned("container", role="sandbox")
    docker.run("rm", "-f", box.container)
    start = time.monotonic()
    with pytest.raises(DockerError):
        box.run(("true",), 2)
    assert time.monotonic() - start < 5
    box.close()
    box.close()
    assert all(volume in docker.owned("volume") for volume in snapshots)
    assert not docker.owned("volume", role="scratch")


def test_cleanup_failure_removes_container(docker, sandbox_factory, monkeypatch):
    box = sandbox_factory()
    original = docker.run

    def fail_cleanup(*args, **kwargs):
        if args[:1] == ("exec",) and args[-1].startswith("import os,signal,time"):
            raise DockerError("docker_failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", fail_cleanup)
    assert box.run(("true",), 3).exit_code == 0
    assert box.container not in docker.owned("container")
    assert box.survivors() == ()


def test_scratch_removed_snapshot_preserved(docker, sandbox_factory):
    box = sandbox_factory()
    snapshots = docker.owned("volume", role="snapshot")
    scratch = docker.owned("volume", role="scratch")
    assert scratch
    box.close()
    box.close()
    assert box.container not in docker.owned("container")
    assert all(volume not in docker.owned("volume") for volume in scratch)
    assert all(volume in docker.owned("volume") for volume in snapshots)


def test_image_is_content_addressed(docker, image):
    from aegisflow.runtime.sandbox import ensure_image

    assert image.startswith("sha256:") and len(image) == 71
    assert ensure_image(docker) == image
    assert (
        docker.run("image", "inspect", "--format", "{{.Config.User}}", image).stdout.strip() == b"10001:10001"
    )


def test_external_kill_raises_docker_error(docker, sandbox_factory):
    box = sandbox_factory()
    assert box.container in docker.owned("container")
    docker.run("kill", box.container)
    with pytest.raises(DockerError, match="^docker_failed$"):
        box.run(("true",), 2)
    assert box.container not in docker.owned("container")


def test_start_refuses_foreign_scratch(docker, image):
    from uuid import uuid4

    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.sandbox import Sandbox

    snapshot = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    spec = build_spec(grant, Snapshot(volume=snapshot, tree_digest="a" * 64), Limits(), image=image)
    assert spec.scratch_volume is not None
    foreign = Docker(uuid4().hex)
    foreign.run("volume", "create", *foreign.labels(), spec.scratch_volume)
    try:
        with pytest.raises(DockerError, match="^docker_failed$"):
            Sandbox.start(docker, spec)
        assert not docker.owned("container")
        assert spec.scratch_volume in foreign.owned("volume")
    finally:
        for identifier in docker.owned("container"):
            docker.run("rm", "-f", identifier)
        for identifier in foreign.owned("volume"):
            foreign.run("volume", "rm", identifier)


def test_exec_environment_is_passed_only_to_client(monkeypatch):
    import subprocess

    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.output import ToolOutput
    from aegisflow.runtime.sandbox import Sandbox

    seen = {}

    def fake_capture(argv, stdin, timeout, *, env=None):
        seen.update(argv=argv, env=env)
        return subprocess.CompletedProcess(argv, 0, b"ok", b""), False, False

    monkeypatch.setattr("aegisflow.runtime.sandbox.capture", fake_capture)
    client = Docker("test")
    monkeypatch.setattr(client, "run", lambda *args, **kwargs: None)
    box = Sandbox(client, "container", None)
    value = "private" + "-value"
    result = box.run(["true"], 1, env={"CUSTOM_VALUE": value})
    assert isinstance(result, ToolOutput)
    assert value not in seen["argv"] and seen["env"]["CUSTOM_VALUE"] == value
    assert seen["argv"][seen["argv"].index("--env") + 1] == "CUSTOM_VALUE"
    for name in ("LD_PRELOAD", "PATH", "HOME", "DOCKER_HOST", "bad-name"):
        with pytest.raises(ValueError):
            box.run(["true"], 1, env={name: value})


def test_exec_environment_is_not_stored_in_container(docker, sandbox_factory):
    box = sandbox_factory()
    value = "runtime" + "-private-value"
    result = box.run(
        ("python", "-c", "import os; print(os.environ['CUSTOM_VALUE'])"), 5, env={"CUSTOM_VALUE": value}
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == value
    inspected = docker.run("inspect", box.container).stdout
    assert value.encode() not in inspected


def test_snapshot_skipped_link_metadata_round_trips_without_changing_empty_snapshots():
    from aegisflow.runtime.sandbox import Snapshot

    snapshot = Snapshot(volume="snapshot", tree_digest="a" * 64)
    assert snapshot.model_dump() == {"volume": "snapshot", "tree_digest": "a" * 64}
    snapshot = snapshot.model_copy(update={"skipped_links": ("ignored-link",)})
    assert Snapshot.model_validate_json(snapshot.model_dump_json()).skipped_links == ("ignored-link",)
