"""Sandbox chỉ gắn volume; dọn cả hậu duệ trong PID namespace."""

import hashlib
import json
import re
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from pydantic import Field

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.runtime.docker import CAP, Docker, DockerError, capture, stream
from aegisflow.runtime.output import ToolOutput

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")]
_PROCESSES = """import os,json
me=os.getpid()
print(json.dumps([int(p) for p in os.listdir('/proc') if p.isdigit() and int(p) not in (1,me)]))
"""
_KILL = """import os,signal,time
me=os.getpid()
for _ in range(100):
 targets=[int(p) for p in os.listdir('/proc') if p.isdigit() and int(p) not in (1,me)]
 if not targets: break
 for pid in targets:
  try: os.kill(pid,signal.SIGKILL)
  except ProcessLookupError: pass
 time.sleep(.01)
else: raise SystemExit(1)
"""


class Limits(Contract):
    cpus: Annotated[float, Field(gt=0)] = 4
    memory_bytes: Annotated[int, Field(gt=0)] = 8 * 1024**3
    pids: Annotated[int, Field(gt=0)] = 512
    disk_bytes: Annotated[int, Field(gt=0)] = 20 * 10**9


class Grant(Contract):
    install_id: Name
    attempt_id: Name
    request_id: Name
    generation: Annotated[int, Field(ge=0)]
    policy_epoch: Annotated[int, Field(ge=0)]
    writable: bool


class Snapshot(Contract):
    volume: Name
    tree_digest: Sha256
    skipped_links: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)


class ContainerSpec(Contract):
    grant: Grant
    snapshot: Snapshot
    limits: Limits
    image: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    network: Name = "none"
    scratch_volume: Name | None
    skills: Snapshot | None = None
    # Chuỗi do `dependency_mount` dựng; mẫu này không cho gắn gì khác.
    dependencies: (
        Annotated[
            str,
            Field(
                pattern=r"^type=volume,src=[a-zA-Z0-9][a-zA-Z0-9_.-]*,dst=/workspace/node_modules,readonly$"
            ),
        ]
        | None
    ) = None

    def argv(self) -> tuple[str, ...]:
        limits = self.limits
        workspace = f"type=volume,src={self.snapshot.volume},dst=/workspace"
        args = (
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=67108864,mode=1777",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            "--cpus",
            f"{limits.cpus:g}",
            "--memory",
            str(limits.memory_bytes),
            "--memory-swap",
            str(limits.memory_bytes),
            "--pids-limit",
            str(limits.pids),
            "--ulimit",
            f"fsize={limits.disk_bytes}:{limits.disk_bytes}",
            "--ulimit",
            "core=0:0",
            "--network",
            self.network,
            "--mount",
            workspace + ("" if self.grant.writable else ",readonly"),
        )
        if self.dependencies is not None:
            args += ("--mount", self.dependencies)
        if self.skills is not None:
            args += ("--mount", f"type=volume,src={self.skills.volume},dst=/skills,readonly")
        if self.scratch_volume is not None:
            args += ("--mount", f"type=volume,src={self.scratch_volume},dst=/build")
        labels = Docker(self.grant.install_id).labels(
            attempt=self.grant.attempt_id, request=self.grant.request_id, role="sandbox"
        )
        return (*args, *labels, self.image)


def build_spec(
    grant: Grant,
    snapshot: Snapshot,
    limits: Limits,
    *,
    image: str,
    network: str | None = None,
    skills: Snapshot | None = None,
    dependencies: str | None = None,
) -> ContainerSpec:
    digest = hashlib.sha256((grant.model_dump_json() + snapshot.model_dump_json()).encode()).hexdigest()
    return ContainerSpec(
        grant=grant,
        snapshot=snapshot,
        skills=skills,
        dependencies=dependencies,
        limits=limits,
        image=image,
        network="none" if network is None else network,
        scratch_volume=None if grant.writable else f"scratch-{digest}",
    )


def ensure_image(docker: Docker, dockerfile: str = "sandbox.Dockerfile") -> str:
    if dockerfile not in ("sandbox.Dockerfile", "checks.Dockerfile", "node.Dockerfile"):
        raise ValueError("invalid_dockerfile")
    path = Path(__file__).resolve().parents[3] / "deploy/runtime" / dockerfile
    content = path.read_bytes()
    tag = "aegisflow-sandbox:" + hashlib.sha256(content).hexdigest()
    result = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    if result.returncode:
        docker.run(
            "build",
            "--pull=false",
            "--network",
            "none",
            *docker.labels(role="sandbox-image"),
            "--tag",
            tag,
            "-",
            stdin=content,
            timeout=120,
        )
        result = docker.run("image", "inspect", "--format", "{{.Id}}", tag)
    identifier = result.stdout.decode().strip()
    if len(identifier) != 71 or not identifier.startswith("sha256:"):
        raise DockerError("docker_failed")
    return identifier


def _split(path: str, roots: tuple[str, ...]) -> list[str]:
    """Đường dẫn tương đối tính từ /workspace. `..` bị từ chối chứ không được rút gọn."""
    absolute = path if path.startswith("/") else "/workspace/" + path
    parts = ["", *(part for part in absolute.split("/") if part not in ("", "."))]
    if len(parts) < 3 or parts[1] not in roots or ".." in parts:
        raise ValueError("invalid_path")
    return parts


class Sandbox:
    def __init__(self, docker: Docker, container: str, scratch: str | None):
        self.docker = docker
        self.container = container
        self.scratch = scratch
        self._lock = threading.RLock()
        self._close_lock = threading.Lock()
        self._closed = False

    @classmethod
    def start(cls, docker: Docker, spec: ContainerSpec) -> "Sandbox":
        if spec.grant.install_id != docker.install_id or spec.snapshot.volume not in docker.owned("volume"):
            raise DockerError("docker_failed")
        if spec.skills is not None and spec.skills.volume not in docker.owned("volume"):
            raise DockerError("docker_failed")
        instance = cls(docker, "sandbox-" + uuid4().hex, spec.scratch_volume)
        try:
            if instance.scratch:
                docker.run(
                    "volume",
                    "create",
                    *docker.labels(role="scratch", attempt=spec.grant.attempt_id),
                    instance.scratch,
                )
                if instance.scratch not in docker.owned("volume", role="scratch"):
                    raise DockerError("docker_failed")
            created = docker.run("create", "--pull", "never", "--name", instance.container, *spec.argv())
            instance.container = created.stdout.decode().strip()
            docker.run("start", instance.container)
            return instance
        except BaseException:
            instance.close()
            raise

    def run(
        self,
        argv: Sequence[str],
        timeout_s: float,
        cwd: str = "/workspace",
        env: Mapping[str, str] | None = None,
    ) -> ToolOutput:
        return self._run(argv, timeout_s, cwd, env=env)

    def _run(
        self,
        argv: Sequence[str],
        timeout_s: float,
        cwd: str,
        content: bytes | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> ToolOutput:
        if not argv or any("\0" in arg for arg in argv) or not 0 < timeout_s <= 600:
            raise ValueError("Invalid command")
        if env and any(
            not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            or name in {"PATH", "HOME"}
            or name.startswith(("DOCKER_", "LD_"))
            or "\0" in value
            for name, value in env.items()
        ):
            raise ValueError("Invalid environment")
        with self._lock:
            if self._closed:
                raise DockerError("docker_failed")
            try:
                result, truncated, timed_out = capture(
                    (
                        "docker",
                        "exec",
                        *(part for name in (env or {}) for part in ("--env", name)),
                        *(("-i",) if content is not None else ()),
                        "--workdir",
                        cwd,
                        self.container,
                        *argv,
                    ),
                    content,
                    timeout_s,
                    env=env,
                )
            finally:
                try:
                    self.docker.run("exec", self.container, "python", "-I", "-c", _KILL, timeout=4)
                except DockerError:
                    existed = self.container in self.docker.owned("container")
                    running = (
                        existed
                        and self.docker.run(
                            "inspect", "--format", "{{.State.Running}}", self.container
                        ).stdout.strip()
                        == b"true"
                    )
                    self.close()
                    if not running:
                        raise
            outputs = tuple(
                data.decode("utf-8", errors="replace").encode("utf-8")
                for data in (result.stdout, result.stderr)
            )
            return ToolOutput(
                exit_code=None if timed_out else result.returncode,
                stdout=outputs[0][:CAP].decode("utf-8", errors="ignore"),
                stderr=outputs[1][:CAP].decode("utf-8", errors="ignore"),
                timed_out=timed_out,
                truncated=truncated or any(len(data) > CAP for data in outputs),
            )

    def read_file(self, path: str) -> ToolOutput:
        parts = _split(path, ("workspace", "build", "skills"))
        script = """import os,sys,stat
fd=os.open('/'+sys.argv[1],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in sys.argv[2:-1]:
  new=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
  os.close(fd); fd=new
 f=os.open(sys.argv[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 try:
  if not stat.S_ISREG(os.fstat(f).st_mode): raise ValueError('invalid file')
  while data:=os.read(f,65536): os.write(1,data)
 finally: os.close(f)
finally: os.close(fd)
"""
        return self.run(("python", "-I", "-c", script, *parts[1:]), 20)

    def read_bytes(self, path: str, *, limit: int = CAP) -> bytes:
        """Đọc file thường theo byte, không đổi giới hạn output lệnh."""
        if not 0 < limit <= 20 * 1024**2:
            raise ValueError("invalid_limit")
        parts = _split(path, ("build",))
        script = """import os,sys,stat
fd=os.open('/'+sys.argv[1],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in sys.argv[2:-2]:
  new=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
  os.close(fd); fd=new
 f=os.open(sys.argv[-2],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 try:
  if not stat.S_ISREG(os.fstat(f).st_mode): raise ValueError('invalid_file')
  remaining=int(sys.argv[-1])+1
  while remaining and (data:=os.read(f,min(65536,remaining))):
   os.write(1,data); remaining-=len(data)
 finally: os.close(f)
finally: os.close(fd)
"""
        with self._lock:
            if self._closed:
                raise DockerError("docker_failed")
            with stream(
                ("exec", self.container, "python", "-I", "-c", script, *parts[1:], str(limit)),
                stdout=True,
                timeout=20,
            ) as pipe:
                assert pipe is not None
                data = pipe.read(limit + 1)
            if len(data) > limit:
                raise ValueError("too_large")
            return data

    def write_file(self, path: str, content: str) -> ToolOutput:
        path = "/".join(_split(path, ("workspace", "build")))
        return self._run(
            (
                "python",
                "-I",
                "-c",
                "import pathlib,sys; p=pathlib.Path(sys.argv[1]); "
                "p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(sys.stdin.buffer.read())",
                path,
            ),
            20,
            "/workspace",
            content.encode(),
        )

    def survivors(self) -> tuple[int, ...]:
        with self._lock:
            if self._closed:
                return ()
            result = self.docker.run("exec", self.container, "python", "-I", "-c", _PROCESSES)
            return tuple(json.loads(result.stdout))

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            owned = self.docker.owned("container")
            identifier = self.container
            if identifier not in owned:
                inspected = self.docker.run("inspect", "--format", "{{.Id}}", identifier, check=False)
                identifier = inspected.stdout.decode().strip()
            if identifier in owned:
                self.docker.run("rm", "-f", identifier)
            if self.scratch is not None and self.scratch in self.docker.owned("volume", role="scratch"):
                self.docker.run("volume", "rm", self.scratch)
            self._closed = True
