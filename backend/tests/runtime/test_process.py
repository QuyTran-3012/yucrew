import fcntl
import json
import os
import socket
import struct
import subprocess
import time
from uuid import uuid4

import pytest

from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.process import find, terminate
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec


def test_created_before_record_is_found_and_removed(docker, image):
    attempt = uuid4().hex
    identifier = (
        docker.run(
            "create",
            "--pull",
            "never",
            *docker.labels(attempt=attempt, role="controller"),
            image,
            "sleep",
            "30",
        )
        .stdout.decode()
        .strip()
    )
    identities = find(docker, attempt)
    assert len(identities) == 1 and identities[0].container_id == identifier
    receipt = terminate(docker, attempt, 3)
    assert receipt.extinction == "confirmed" and receipt.survivors == 0
    assert find(docker, attempt) == ()


def test_running_both_roles_and_other_install_untouched(docker, image):
    attempt = uuid4().hex
    other = Docker(uuid4().hex)
    foreign = (
        other.run(
            "create",
            "--pull",
            "never",
            *other.labels(attempt=attempt, role="controller"),
            image,
            "sleep",
            "30",
        )
        .stdout.decode()
        .strip()
    )
    try:
        for role in ("controller", "sandbox"):
            docker.run(
                "run",
                "--pull",
                "never",
                "-d",
                *docker.labels(attempt=attempt, role=role),
                image,
                "sleep",
                "30",
            )
        assert len(find(docker, attempt)) == 2
        assert terminate(docker, attempt, 4).extinction == "confirmed"
        assert other.owned("container", attempt=attempt) == (foreign,)
    finally:
        for identifier in other.owned("container", attempt=attempt):
            other.run("rm", "-f", identifier)


@pytest.mark.parametrize("body", ["exit 1", "exec sleep 5", "sleep 5"])
def test_docker_failure_unknown_within_deadline(tmp_path, monkeypatch, body):
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\n" + body + "\n")
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + ":/usr/bin:/bin")
    start = time.monotonic()
    result = terminate(Docker("unreachable"), "attempt", 0.4)
    assert result.extinction == "unknown"
    assert time.monotonic() - start < 1


def test_changed_started_at_is_reported_without_removal(docker, image, monkeypatch):
    attempt = uuid4().hex
    docker.run(
        "run",
        "--pull",
        "never",
        "-d",
        *docker.labels(attempt=attempt, role="controller"),
        image,
        "sleep",
        "30",
    )
    identifier = find(docker, attempt)[0].container_id
    original = docker.run
    inspections = 0

    def run(*args, **kwargs):
        nonlocal inspections
        if args == ("inspect", identifier):
            inspections += 1
            if inspections == 2:
                assert identifier in docker.owned("container", attempt=attempt, role="controller")
                original("restart", "-t", "0", identifier)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", run)
    receipt = terminate(docker, attempt, 3)
    assert receipt.extinction == "unknown" and receipt.survivors == 1
    assert find(docker, attempt)[0].container_id == identifier


def sandbox_for(docker, image, session):
    volume = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=session.attempt_id,
        request_id=session.request_id,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    spec = build_spec(grant, Snapshot(volume=volume, tree_digest="a" * 64), Limits(), image=image)
    identifier = docker.run("create", "--pull", "never", *spec.argv()).stdout.decode().strip()
    docker.run("start", identifier)
    return Sandbox(docker, identifier, None)


def assert_network_blocked(docker, session, identifier):
    network = "other-" + uuid4().hex
    NetworkPool().create(docker, network, internal=True, labels={"role": "other-test"})
    image = docker.run("inspect", "--format", "{{.Image}}", identifier).stdout.decode().strip()
    script = (
        "import socket,pathlib; s=socket.socket(); s.bind(('0.0.0.0',8081)); "
        "s.listen(); pathlib.Path('/out/peer-ready').touch(); s.accept(); "
        "pathlib.Path('/out/peer-hit').touch()"
    )
    peer = (
        docker.run(
            "run",
            "--pull",
            "never",
            "-d",
            *docker.labels(role="peer"),
            "--network",
            network,
            "--entrypoint",
            "python",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--mount",
            f"type=bind,src={session.data_dir},dst=/out",
            image,
            "-I",
            "-c",
            script,
        )
        .stdout.decode()
        .strip()
    )
    address = json.loads(
        docker.run("inspect", "--format", "{{json .NetworkSettings.Networks}}", peer).stdout
    )[network]["IPAddress"]
    deadline = time.monotonic() + 3
    while not (session.data_dir / "peer-ready").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    with socket.socket() as host:
        host.bind(("0.0.0.0", 0))
        host.listen()
        addresses = []
        for _, name in socket.if_nameindex():
            if name != "lo":
                try:
                    data = fcntl.ioctl(host.fileno(), 0x8915, struct.pack("256s", name.encode()))
                    addresses.append(socket.inet_ntoa(data[20:24]))
                except OSError:
                    pass
        assert addresses, "host_ipv4_missing"
        targets = [(address, 8081), *[(ip, host.getsockname()[1]) for ip in addresses]]
        probe = (
            "import socket,json,sys; results=[]\n"
            "for target in json.loads(sys.argv[1]):\n"
            " s=socket.socket(); s.settimeout(.2); results.append(s.connect_ex(tuple(target))); s.close()\n"
            "assert all(results)\n"
        )
        assert (
            docker.run(
                "exec", identifier, "python", "-I", "-c", probe, json.dumps(targets), timeout=2
            ).returncode
            == 0
        )
        host.settimeout(0.05)
        with pytest.raises(TimeoutError):
            host.accept()
    assert not (session.data_dir / "peer-hit").exists()


class ScriptedDocker(Docker):
    """Trả lời theo kịch bản: mỗi lần liệt kê controller lấy một phần tử, lỗi thì ném ra."""

    def __init__(self, listings, *, vanished=()):
        super().__init__("scripted")
        self.listings, self.vanished, self.calls = list(listings), set(vanished), []

    def run(self, *args, stdin=None, timeout: float = 30, check=True):
        self.calls.append(args[0])
        out = b""
        if args[0] == "ps" and args[-1].endswith("role=controller"):
            answer = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
            if isinstance(answer, DockerError):
                raise answer
            out = "\n".join(answer).encode()
        elif args[0] == "inspect" and args[1] in self.vanished:
            raise DockerError("docker_failed")
        return subprocess.CompletedProcess(args, 0, out, b"")


@pytest.mark.parametrize(
    "client",
    [
        ScriptedDocker([DockerError("docker_timeout"), ()]),
        ScriptedDocker([("gone",), ()], vanished=("gone",)),
    ],
    ids=["one_slow_answer", "removed_while_looking"],
)
def test_one_failed_question_is_asked_again(client):
    receipt = terminate(client, "attempt", 5)
    assert (receipt.extinction, receipt.survivors) == ("confirmed", 0)


@pytest.mark.parametrize("code", ["docker_failed", "docker_unavailable", "docker_timeout"])
def test_repeated_failures_never_confirm(code):
    client = ScriptedDocker([DockerError(code)])
    started = time.monotonic()
    assert terminate(client, "attempt", 1).extinction == "unknown"
    assert time.monotonic() - started < 2
    # Docker hỏng hẳn thì bỏ sớm, không giữ vòng phục hồi tới hết hạn.
    assert code == "docker_timeout" or len(client.calls) <= 4


def test_a_container_that_cannot_be_read_is_never_confirmed():
    client = ScriptedDocker([("stuck",)], vanished=("stuck",))
    receipt = terminate(client, "attempt", 1)
    assert (receipt.extinction, receipt.survivors) == ("unknown", 1)


def test_find_allows_slow_docker_answers(docker, image, monkeypatch):
    attempt = uuid4().hex
    docker.run("create", *docker.labels(attempt=attempt, role="controller"), image, "true")
    original = docker.run

    def slow(*args, **kwargs):
        if args[0] in ("ps", "inspect"):
            time.sleep(1.1)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", slow)
    assert len(find(docker, attempt)) == 1
