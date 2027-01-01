import threading
import time
from concurrent.futures import ThreadPoolExecutor

from aegisflow.runtime.capacity import DiskGuard, acquire_slot


def test_slots_wait_for_removal_and_race(docker, image, tmp_path):
    stop = threading.Event()
    lock = tmp_path / "slots.lock"
    slots = [acquire_slot(docker, lock, attempt_id="a", wait_s=0.02, stop=stop) for _ in range(3)]
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(acquire_slot, docker, lock, attempt_id="a", wait_s=0.02, stop=stop)
            time.sleep(0.2)
            assert not future.done()
            assert len(docker.owned("container", role="sandbox", attempt="a")) == 3
            # Trả ô cả khi chờ quá hạn: ô sót lại làm các bài sau chờ mãi.
            future.add_done_callback(lambda done: None if done.exception() else done.result().release())
            slots.pop().release()
            future.result(timeout=30)
    finally:
        stop.set()
        for slot in slots:
            slot.release()

    stop.clear()
    barrier = threading.Barrier(6, timeout=5)
    maximum = 0
    mutex = threading.Lock()

    def contender():
        nonlocal maximum
        barrier.wait()
        slot = acquire_slot(docker, lock, attempt_id="a", wait_s=0.02, stop=stop)
        try:
            with mutex:
                maximum = max(maximum, len(docker.owned("container", role="sandbox")))
            time.sleep(0.1)
        finally:
            slot.release()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: contender(), range(6)))
    assert maximum == 3


def test_disk_guard_closes_only_target(docker, sandbox_factory):
    target = sandbox_factory(writable=True)
    neighbour = sandbox_factory(writable=True)
    volumes = (
        docker.run(
            "inspect",
            "--format",
            '{{range .Mounts}}{{if eq .Destination "/workspace"}}{{.Name}}{{end}}{{end}}',
            target.container,
        )
        .stdout.decode()
        .strip()
    )
    from aegisflow.runtime.docker import DockerError

    def write_files():
        try:
            target.run(
                (
                    "python",
                    "-c",
                    "import pathlib,time; p=pathlib.Path('/workspace'); "
                    "exec(\"for i in range(2000):\\n f=p/str(i); f.write_bytes(b'x'*4096); "
                    'f.chmod(0); time.sleep(.01)")',
                ),
                20,
            )
        except DockerError:
            pass

    writer = threading.Thread(target=write_files)
    guard = DiskGuard(docker, target, (volumes,), 50000, interval_s=0.1)
    writer.start()
    guard.start()
    try:
        guard.join(timeout=10)
        assert guard.exceeded
        assert target.container not in docker.owned("container")
        writer.join(timeout=5)
        assert not writer.is_alive()
        assert neighbour.run(("true",), 5).exit_code == 0
    finally:
        guard.stop()
        guard.join(timeout=10)
        target.close()
        writer.join(timeout=5)


def test_slots_are_shared_across_processes_and_isolated(docker, image, tmp_path):
    import subprocess
    import sys
    from uuid import uuid4

    from aegisflow.runtime.docker import Docker

    other = Docker(uuid4().hex)
    slots = []
    try:
        stop = threading.Event()
        lock = tmp_path / "slots.lock"
        slots = [acquire_slot(docker, lock, attempt_id="a", wait_s=0.02, stop=stop) for _ in range(3)]
        other_slot = acquire_slot(other, tmp_path / "other.lock", attempt_id="a", wait_s=0.02, stop=stop)
        code = (
            "import sys,threading; from pathlib import Path; "
            "from aegisflow.runtime.docker import Docker; "
            "from aegisflow.runtime.capacity import acquire_slot; "
            "s=acquire_slot(Docker(sys.argv[1]),Path(sys.argv[2]),"
            "attempt_id='a',wait_s=.02,stop=threading.Event()); "
            "s.release()"
        )
        process = subprocess.Popen([sys.executable, "-c", code, docker.install_id, str(lock)])
        try:
            time.sleep(0.4)
            assert process.poll() is None
            slots.pop().release()
            assert process.wait(timeout=8) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        other_slot.release()
    finally:
        for slot in slots:
            slot.release()
        for container in other.owned("container"):
            other.run("rm", "-f", container)


def test_guard_closes_after_two_measurement_failures(docker, sandbox_factory, monkeypatch):
    from aegisflow.runtime.docker import DockerError

    target = sandbox_factory(writable=True)
    calls = []

    def fail():
        calls.append(1)
        raise DockerError("docker_failed")

    guard = DiskGuard(docker, target, ("unused",), 100, interval_s=0.01)
    monkeypatch.setattr(guard, "_measure", fail)
    closes = []
    close = target.close

    def flaky_close():
        closes.append(1)
        if len(closes) == 1:
            raise DockerError("docker_timeout")
        close()

    monkeypatch.setattr(target, "close", flaky_close)
    guard.start()
    guard.join(timeout=5)
    assert not guard.is_alive()
    assert len(calls) == 2
    assert not guard.exceeded
    assert len(closes) == 2
    assert target.container not in docker.owned("container")


def test_slot_start_replaces_reservation(docker, image, tmp_path):
    from uuid import uuid4

    from aegisflow.runtime.sandbox import Grant, Limits, Snapshot, build_spec

    volume = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    spec = build_spec(grant, Snapshot(volume=volume, tree_digest="a" * 64), Limits(), image=image)
    slot = acquire_slot(docker, tmp_path / "slots.lock", attempt_id="a", wait_s=0.02, stop=threading.Event())
    sandbox = None
    try:
        sandbox = slot.start(spec)
        assert docker.owned("container", role="sandbox") == (sandbox.container,)
        assert sandbox.run(("true",), 5).exit_code == 0
    finally:
        slot.release()
        if sandbox is not None:
            sandbox.close()
