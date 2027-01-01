"""Mạng riêng cho request, proxy có danh sách cho phép và DB dùng tạm."""

import hashlib
import ipaddress
import json
import os
import secrets
import ssl
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, ValidationError

from aegisflow.contracts.base import Contract
from aegisflow.runtime.docker import Docker, DockerError, capture
from aegisflow.runtime.provider_egress import Origin, Trust
from aegisflow.runtime.sandbox import Name, ensure_image

HARDENING = (
    "--read-only",
    "--tmpfs",
    "/tmp:rw,nosuid,nodev,size=67108864,mode=1777",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--memory",
    "268435456",
    "--memory-swap",
    "268435456",
    "--pids-limit",
    "64",
    "--cpus",
    "1",
    "--ulimit",
    "core=0:0",
    "--ulimit",
    "fsize=67108864:67108864",
    "--log-opt",
    "max-size=10m",
    "--log-opt",
    "max-file=1",
)
# Cờ đứng sau ghi đè cờ trước. tmpfs của dữ liệu tính vào bộ nhớ.
DATABASE_LIMITS = ("--memory", "2g", "--memory-swap", "2g", "--pids-limit", "256", "--ulimit", "fsize=-1:-1")


class NetworkError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Allow(Contract):
    host: Annotated[str, Field(min_length=1, max_length=253, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]*$")]
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]
    allow_private: bool = False


class DatabaseGrant(Contract):
    host: Name
    port: Annotated[int, Field(ge=1, le=65535)]
    user: str
    password: Annotated[str, Field(repr=False)]
    name: str


class Decision(Contract):
    host: str | None
    port: int | None
    allowed: bool


class NetworkPool:
    def __init__(self, cidr: str = "10.213.0.0/16", prefix: int = 28):
        network = ipaddress.IPv4Network(cidr)
        if not network.prefixlen <= prefix <= 30:
            raise ValueError("Invalid network prefix")
        self.subnets = tuple(str(subnet) for subnet in network.subnets(new_prefix=prefix))

    def create(self, docker: Docker, name: str, *, internal: bool, labels: Mapping[str, str]) -> str:
        offset = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8]) % len(self.subnets)
        for i in range(len(self.subnets)):
            subnet = self.subnets[(offset + i) % len(self.subnets)]
            result = docker.run(
                "network",
                "create",
                "--ipv6=false",
                "--subnet",
                subnet,
                *docker.labels(**dict(labels)),
                *(
                    ("--internal", "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated")
                    if internal
                    else ()
                ),
                name,
                check=False,
            )
            if result.returncode == 0:
                return result.stdout.decode().strip()
            if b"pool overlaps with other one on this address space" not in result.stderr.lower():
                raise DockerError("docker_failed")
        raise NetworkError("network_pool_exhausted")


class RelayLimits(Contract):
    headers: int = 32768
    body: int = 32 * 1024 * 1024
    connect: float = 10
    idle: float = 600
    total: float = 3600


class ProviderRelay(Contract):
    origin: str
    key_file: Path
    token: Annotated[str, Field(min_length=32, max_length=256, repr=False, pattern=r"^[a-zA-Z0-9_-]+$")]
    style: Literal["x-api-key", "bearer"]
    paths: tuple[tuple[str, str], ...]
    limits: RelayLimits = RelayLimits()


class RequestNetwork:
    def __init__(
        self,
        docker: Docker,
        request_id: str,
        allowlist: tuple[Allow, ...],
        *,
        pool: NetworkPool,
        relay: ProviderRelay | None = None,
        trust: Trust | None = None,
        attempt_id: str | None = None,
    ):
        self.docker = docker
        self.request_id = request_id
        self.relay, self.trust = relay, trust
        self.attempt_labels = {"attempt": attempt_id} if attempt_id is not None else {}
        origin = Origin(relay.origin) if relay else None
        self.allowlist = tuple(
            a for a in allowlist if origin is None or (a.host.lower(), a.port) != (origin.host, origin.port)
        )
        self.pool = pool
        stem = "request-" + uuid4().hex
        self._stem = stem
        self.internal = stem + "-internal"
        self.egress = stem + "-egress"
        self._proxy = stem + "-proxy"
        self.proxy_url: str | None = None
        self.relay_url: str | None = None
        self._started = False

    def start(self) -> "RequestNetwork":
        if self._started:
            return self
        try:
            labels = {"request": self.request_id, "network": self._stem, **self.attempt_labels}
            self.pool.create(self.docker, self.internal, internal=True, labels=labels)
            if self.allowlist or self.relay:
                self.pool.create(self.docker, self.egress, internal=False, labels=labels)
            if self.allowlist:
                script = Path(__file__).resolve().parents[3] / "deploy/runtime/egress_proxy.py"
                self._bridge(
                    "proxy",
                    script.read_text(),
                    json.dumps(tuple(entry.model_dump() for entry in self.allowlist)),
                )
                self.proxy_url = f"http://{self._proxy}:3128"
            if self.relay:
                self._relay()
            self._started = True
            return self
        except BaseException:
            self.close()
            raise

    def _bridge(self, role: str, source: str, config: str, mounts: tuple[str, ...] = ()) -> None:
        name = self._stem + "-" + role
        identifier = (
            self.docker.run(
                "create",
                "--pull",
                "never",
                "--name",
                name,
                *self.docker.labels(
                    request=self.request_id, network=self._stem, role=role, **self.attempt_labels
                ),
                "--network",
                self.internal,
                *HARDENING,
                "--user",
                f"{os.getuid()}:{os.getgid()}" if role == "relay" else "10001:10001",
                *mounts,
                ensure_image(self.docker),
                "python",
                "-I",
                "-u",
                "-c",
                source,
                config,
            )
            .stdout.decode()
            .strip()
        )
        if identifier not in self.docker.owned("container", network=self._stem, role=role):
            raise DockerError("docker_failed")
        self.docker.run("network", "connect", self.egress, identifier)
        self.docker.run("start", identifier)
        self.docker.run(
            "exec",
            identifier,
            "python",
            "-c",
            """
import socket,time
end=time.monotonic()+5
while True:
 try:
  socket.create_connection(('127.0.0.1',3128),.2).close()
  break
 except OSError:
  if time.monotonic()>end: raise SystemExit(1)
  time.sleep(.02)
""",
            timeout=7,
        )

    def _relay(self) -> None:
        assert self.relay is not None
        config = self.relay.model_dump(mode="json")
        mounts = ("--mount", f"type=bind,src={self.relay.key_file.resolve()},dst=/run/provider-key,readonly")
        config["key_file"] = "/run/provider-key"
        if self.trust:
            config["test_addresses"] = self.trust.addresses
        if self.trust and self.trust.ca_file:
            ca = Path(self.trust.ca_file).resolve()
            config["test_ca"] = "/run/provider-ca"
        else:
            ca_path = ssl.get_default_verify_paths().cafile
            if ca_path is None:
                raise NetworkError("tls_failed")
            ca = Path(ca_path).resolve()
            config["ca_file"] = "/run/provider-ca"
        mounts += ("--mount", f"type=bind,src={ca},dst=/run/provider-ca,readonly")
        source = "\n".join(
            Path(__file__).with_name(name).read_text()
            for name in ("provider_egress_wire.py", "provider_egress.py")
        )
        self._bridge("relay", source, json.dumps(config), mounts)
        self.relay_url = f"http://{self._stem}-relay:3128"

    def decisions(self) -> tuple[Decision, ...]:
        decisions = []
        for identifier in self.docker.owned("container", network=self._stem, role="proxy"):
            result = self.docker.run("logs", identifier)
            for line in result.stdout.splitlines():
                try:
                    decisions.append(Decision.model_validate_json(line))
                except ValidationError:
                    continue  # dòng báo cắt bớt khi log quá dài
        return tuple(decisions)

    def add_database(self) -> DatabaseGrant:
        if not self._started:
            raise NetworkError("network_not_started")
        grant = DatabaseGrant(
            host="database-" + uuid4().hex,
            port=5432,
            user="test_" + secrets.token_hex(8),
            password=secrets.token_urlsafe(32),
            name="test_" + secrets.token_hex(8),
        )
        image = (
            self.docker.run("image", "inspect", "--format", "{{.Id}}", "postgres:17").stdout.decode().strip()
        )
        result, _, timed_out = capture(
            (
                "docker",
                "run",
                "-d",
                "--name",
                grant.host,
                *self.docker.labels(request=self.request_id, network=self._stem, role="database"),
                "--network",
                self.internal,
                *HARDENING,
                *DATABASE_LIMITS,
                "--user",
                "999:999",
                "--tmpfs",
                "/var/lib/postgresql/data:rw,nosuid,nodev,size=1073741824,uid=999,gid=999,mode=0700",
                "--tmpfs",
                "/var/run/postgresql:rw,nosuid,nodev,size=1048576,uid=999,gid=999",
                "--env",
                "POSTGRES_USER",
                "--env",
                "POSTGRES_PASSWORD",
                "--env",
                "POSTGRES_DB",
                image,
            ),
            None,
            30,
            env={"POSTGRES_USER": grant.user, "POSTGRES_PASSWORD": grant.password, "POSTGRES_DB": grant.name},
        )
        if timed_out:
            raise DockerError("docker_timeout")
        if result.returncode:
            raise DockerError("docker_failed")
        identifier = result.stdout.decode().strip()
        if identifier not in self.docker.owned("container", network=self._stem, role="database"):
            raise DockerError("docker_failed")
        deadline = time.monotonic() + 20
        while True:
            ready = self.docker.run(
                "exec",
                identifier,
                "pg_isready",
                "-h",
                "127.0.0.1",
                "-U",
                grant.user,
                "-d",
                grant.name,
                check=False,
            )
            if ready.returncode == 0:
                return grant
            if time.monotonic() >= deadline:
                raise NetworkError("database_not_ready")
            time.sleep(0.05)

    @staticmethod
    def sweep(docker: Docker, request_id: str) -> None:
        """Dọn mọi thứ của request sau khi worker chết, gồm cả sandbox và preview."""
        RequestNetwork._remove(docker, request=request_id)

    @staticmethod
    def sweep_attempt(docker: Docker, attempt_id: str) -> None:
        """Thu hồi riêng mạng và relay của attempt đã dừng."""
        RequestNetwork._remove(docker, attempt=attempt_id)

    @staticmethod
    def _remove(docker: Docker, **labels: str) -> None:
        deadline = time.monotonic() + 3
        while True:
            failure = DockerError("docker_failed")
            try:
                for identifier in docker.owned("container", **labels):
                    docker.run("rm", "-f", identifier)
                for identifier in docker.owned("network", **labels):
                    docker.run("network", "rm", identifier)
                if not docker.owned("container", **labels) and not docker.owned("network", **labels):
                    return
            except DockerError as error:
                failure = error
            # Còn sót thì phải báo: bên gọi dựa vào đây để biết lượt chạy đã tắt hẳn hay chưa.
            if time.monotonic() >= deadline:
                raise failure
            time.sleep(0.1)

    def close(self) -> None:
        """Chỉ gỡ mạng, proxy và DB của chính nó; container đang gắn vào thì phải dừng trước."""
        self._remove(self.docker, network=self._stem)
        self._started = False
        self.proxy_url = None
        self.relay_url = None
