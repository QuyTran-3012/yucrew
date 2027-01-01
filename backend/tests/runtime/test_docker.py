import subprocess
import time
from uuid import uuid4

import pytest

from aegisflow.runtime.docker import Docker, DockerError


def test_install_and_error_contract(monkeypatch):
    with pytest.raises(ValueError):
        Docker("")
    client = Docker("test")
    assert client.labels(role="sandbox") == [
        "--label",
        "aegisflow.install=test",
        "--label",
        "aegisflow.role=sandbox",
    ]

    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "Popen", missing)
    with pytest.raises(DockerError, match="^docker_unavailable$"):
        client.run("info")


def test_owned_isolates_installs(docker):
    other = Docker(uuid4().hex)
    identifier = other.run("volume", "create", *other.labels()).stdout.decode().strip()
    try:
        assert identifier in other.owned("volume")
        assert identifier not in docker.owned("volume")
        assert docker.owned("volume", install=other.install_id) == ()
    finally:
        for owned in other.owned("volume"):
            other.run("volume", "rm", owned)
    with pytest.raises(ValueError):
        docker.owned("image")


def test_failure_is_redacted_and_check_false(docker):
    result = docker.run("not-a-docker-command", check=False)
    assert result.returncode != 0
    with pytest.raises(DockerError, match="^docker_failed$"):
        docker.run("not-a-docker-command")


def test_timeout_is_bounded(docker, image):
    name = "timeout-" + uuid4().hex
    try:
        with pytest.raises(DockerError, match="^docker_timeout$"):
            docker.run(
                "run",
                "--name",
                name,
                *docker.labels(),
                "--network",
                "none",
                image,
                "python",
                "-c",
                "import time; time.sleep(20)",
                timeout=0.2,
            )
    finally:
        for identifier in docker.owned("container"):
            if (
                docker.run("inspect", "--format", "{{.Name}}", identifier).stdout.decode().strip()
                == "/" + name
            ):
                docker.run("rm", "-f", identifier)


def test_install_label_cannot_be_overridden():
    with pytest.raises(ValueError):
        Docker("owner").labels(install="other")


def test_capture_preserves_head_and_tail_with_exact_omission():
    import re
    import sys

    from aegisflow.runtime.docker import CAP, capture

    size = 3_000_000
    result, truncated, timed_out = capture(
        (sys.executable, "-c", f"import sys; sys.stdout.write('x'*{size}+'\\nFAILED test_x\\n')"),
        None,
        10,
    )
    assert truncated and not timed_out
    assert len(result.stdout) <= CAP
    assert result.stdout.startswith(b"x" * (256 * 1024))
    assert result.stdout.endswith(b"FAILED test_x\n")
    marker = re.search(rb"\[\.\.\. (\d+) bytes omitted \.\.\.\]", result.stdout)
    assert marker is not None
    assert int(marker.group(1)) == size + len(b"\nFAILED test_x\n") - (
        len(result.stdout) - len(marker.group()) - 2
    )


def test_missing_image_is_never_pulled(docker):
    started = time.monotonic()
    with pytest.raises(DockerError, match="docker_failed"):
        docker.run("run", "--rm", "aegisflow.invalid/missing:1", "true")
    result = docker.run("create", "aegisflow.invalid/missing:1", "true", check=False)
    assert b"No such image" in result.stderr
    assert time.monotonic() - started < 5


def test_volume_removal_waits_for_a_leaving_container(docker, image):
    """Container `--rm` nhả volume chậm khi máy bận: lần xóa có kiểm phải chờ, lần dọn thử thì không."""
    volume = "volume-leaving-" + uuid4().hex
    docker.run("volume", "create", *docker.labels(), volume)
    docker.run("run", "-d", "--rm", *docker.labels(), "-v", f"{volume}:/data", image, "sleep", "2")
    started = time.monotonic()
    assert docker.run("volume", "rm", volume, check=False).returncode
    assert time.monotonic() - started < 1.5
    docker.run("volume", "rm", volume)
    assert docker.owned("volume") == ()


def test_volume_removal_gives_up_while_a_container_stays(docker, image):
    volume = "volume-held-" + uuid4().hex
    docker.run("volume", "create", *docker.labels(), volume)
    container = (
        docker.run("run", "-d", "--rm", *docker.labels(), "-v", f"{volume}:/data", image, "sleep", "60")
        .stdout.decode()
        .strip()
    )
    try:
        with pytest.raises(DockerError, match="docker_failed"):
            docker.run("volume", "rm", volume, timeout=1)
    finally:
        docker.run("rm", "-f", container)
        docker.run("volume", "rm", volume)


def test_late_create_is_removed_after_client_timeout(docker, image, monkeypatch):
    import threading

    from aegisflow.runtime import docker as module

    original = module.capture
    delayed = []

    def capture(argv, *args, **kwargs):
        if argv[1] == "create" and not delayed:
            delayed.append(
                threading.Thread(target=lambda: (time.sleep(0.3), original(argv, *args, **kwargs)))
            )
            delayed[0].start()
            return subprocess.CompletedProcess(argv, -9, b"", b""), False, True
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(module, "capture", capture)
    name = "late-" + uuid4().hex
    with pytest.raises(DockerError, match="docker_timeout"):
        docker.run("create", "--name", name, *docker.labels(role="test"), image, "true", timeout=0.1)
    delayed[0].join()
    assert docker.owned("container", role="test") == ()


def test_late_search_error_preserves_docker_timeout(docker, image, monkeypatch):
    from aegisflow.runtime import docker as module

    def capture(argv, *args, **kwargs):
        if argv[1] == "create":
            return subprocess.CompletedProcess(argv, -9, b"", b""), False, True
        raise DockerError("docker_failed")

    monkeypatch.setattr(module, "capture", capture)
    with pytest.raises(DockerError) as error:
        docker.run("create", *docker.labels(role="test"), image, "true", timeout=0.1)
    assert error.value.code == "docker_timeout"
