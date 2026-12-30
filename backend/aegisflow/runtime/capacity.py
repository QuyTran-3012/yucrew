"""Giới hạn số sandbox và theo dõi dung lượng volume."""

import fcntl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import ContainerSpec, Sandbox, ensure_image


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    with path.open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Slot:
    def __init__(self, docker: Docker, lock_path: Path, container: str):
        self.docker = docker
        self.lock_path = lock_path
        self.container: str | None = container

    def release(self) -> None:
        with _locked(self.lock_path):
            if self.container is not None:
                if self.container in self.docker.owned("container", role="sandbox"):
                    self.docker.run("rm", "-f", self.container)
                self.container = None

    def start(self, spec: ContainerSpec) -> Sandbox:
        with _locked(self.lock_path):
            if self.container is None or self.container not in self.docker.owned("container", role="sandbox"):
                raise DockerError("docker_failed")
            if spec.grant.install_id != self.docker.install_id:
                raise DockerError("docker_failed")
            self.docker.run("rm", "-f", self.container)
            self.container = None
            return Sandbox.start(self.docker, spec)


def acquire_slot(
    docker: Docker,
    lock_path: Path,
    *,
    attempt_id: str,
    limit: int = 3,
    wait_s: float,
    stop: threading.Event,
) -> Slot:
    """Chỗ giữ trước mang nhãn attempt để khi worker chết vẫn có người tìm ra mà dọn."""
    if limit <= 0 or wait_s <= 0:
        raise ValueError("Invalid slot limit or wait")
    image = ensure_image(docker)
    while not stop.is_set():
        with _locked(lock_path):
            if len(docker.owned("container", role="sandbox")) < limit:
                name = "slot-" + uuid4().hex
                result = docker.run(
                    "create",
                    "--name",
                    name,
                    "--network",
                    "none",
                    "--pull",
                    "never",
                    *docker.labels(role="sandbox", attempt=attempt_id),
                    image,
                )
                return Slot(docker, lock_path, result.stdout.decode().strip())
        stop.wait(wait_s)
    raise InterruptedError("Slot acquisition stopped")


class DiskGuard(threading.Thread):
    def __init__(
        self,
        docker: Docker,
        sandbox: Sandbox,
        volumes: tuple[str, ...],
        limit_bytes: int,
        interval_s: float = 5,
    ):
        super().__init__(daemon=True)
        if not volumes or limit_bytes <= 0 or interval_s <= 0:
            raise ValueError("Invalid disk guard configuration")
        self.docker = docker
        self.sandbox = sandbox
        self.volumes = volumes
        self.limit_bytes = limit_bytes
        self.interval_s = interval_s
        self.exceeded = False
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def _measure(self) -> int:
        owned = self.docker.owned("volume")
        if any(volume not in owned for volume in self.volumes):
            raise DockerError("docker_failed")
        image = ensure_image(self.docker)
        mounts = tuple(
            part
            for index, volume in enumerate(self.volumes)
            for part in ("--mount", f"type=volume,src={volume},dst=/measure/{index},readonly")
        )
        result = self.docker.run(
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "DAC_READ_SEARCH",
            "--user",
            "0:0",
            *self.docker.labels(role="disk-guard"),
            *mounts,
            "--entrypoint",
            "du",
            image,
            "-sxB1",
            *(f"/measure/{index}" for index in range(len(self.volumes))),
            timeout=30,
        )
        try:
            lines = result.stdout.splitlines()
            if len(lines) != len(self.volumes):
                raise ValueError
            return sum(int(line.split()[0]) for line in lines)
        except (ValueError, IndexError):
            raise DockerError("docker_failed") from None

    def _close_sandbox(self) -> None:
        """Docker lỗi đúng lúc phải dừng thì thử lại, không bỏ sandbox chạy không ai canh."""
        while not self._stop_event.is_set():
            try:
                return self.sandbox.close()
            except DockerError:
                self._stop_event.wait(self.interval_s)

    def run(self) -> None:
        failures = 0
        while not self._stop_event.is_set():
            try:
                size = self._measure()
                failures = 0
                if size > self.limit_bytes:
                    self.exceeded = True
                    self._close_sandbox()
                    return
            except DockerError:
                failures += 1
                if failures >= 2:
                    self._close_sandbox()
                    return
            if self._stop_event.wait(self.interval_s):
                return
