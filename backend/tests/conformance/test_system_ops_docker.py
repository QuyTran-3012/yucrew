"""Nghiệm thu Docker thật với container riêng và image đã có sẵn."""

from unittest.mock import patch
from uuid import uuid4

from aegisflow.ops.docker import Manager
from aegisflow.runtime.docker import Docker
from tests.runtime.conftest import docker as docker
from tests.runtime.conftest import image as image


def test_manager_isolates_services_and_cleanup(image):
    install = "ops-test-" + uuid4().hex
    docker = Docker(install)
    foreign_docker = Docker(install + "-foreign")
    containers = []

    def create(label: str, service: bool = False, oneoff: bool = False) -> str:
        args = ["create", "--label", f"aegisflow.install={label}"]
        if service:
            args += ["--label", "com.docker.compose.service=worker"]
        if oneoff:
            args += ["--label", "com.docker.compose.oneoff=True"]
        args += [image, "sh", "-c", "echo ops-test; sleep 300"]
        client = docker if label == install else foreign_docker
        ident = client.run(*args).stdout.decode().strip()
        containers.append((client, ident))
        return ident

    try:
        worker = create(install, service=True)
        oneoff = create(install, service=True, oneoff=True)
        stopped = create(install)
        foreign = create(install + "-foreign")
        docker.run("start", worker)
        docker.run("start", oneoff)
        docker.run("start", stopped)
        docker.run("stop", stopped)
        manager = Manager(docker)
        assert manager.service_container("worker") == worker
        assert next(s for s in manager.status()["services"] if s["id"] == "worker")["state"] == "running"
        manager.service_action("worker", "restart")
        assert any("ops-test" in line["text"] for line in manager.logs("worker", 200)["lines"])
        docker.run("stop", oneoff)
        with patch("aegisflow.ops.docker._old", return_value=True):
            listing = manager.cleanup_list()
            ids = {item["id"] for item in listing["items"]}
            assert stopped in ids and foreign not in ids and worker not in ids
            assert oneoff not in ids
            assert manager.cleanup(listing["digest"], (stopped,))["removed"] == [stopped]
        assert docker.run("inspect", oneoff).returncode == 0
        assert docker.run("inspect", foreign).returncode == 0
    finally:
        for client, ident in containers:
            client.run("rm", "-f", ident, check=False)
