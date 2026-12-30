"""Chuyển tiếp socket preview tới mạng riêng."""

import os
import time
from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import HARDENING
from aegisflow.runtime.sandbox import ensure_image

SCRIPT = """import asyncio,os,sys
async def handle(reader,writer):
 try:
  upstream,out=await asyncio.open_connection(sys.argv[2],int(sys.argv[3]))
  async def copy(source,dest):
   try:
    while data:=await source.read(65536):
     dest.write(data)
     await dest.drain()
    if dest.can_write_eof(): dest.write_eof()
   except (OSError,ConnectionError): pass
  await asyncio.gather(copy(reader,out),copy(upstream,writer))
  out.close()
  await out.wait_closed()
 except (OSError,ConnectionError): pass
 finally:
  writer.close()
  await writer.wait_closed()
async def main():
 server=await asyncio.start_unix_server(handle,sys.argv[1])
 os.chmod(sys.argv[1],0o600)
 async with server: await server.serve_forever()
asyncio.run(main())
"""


class PreviewRelay:
    def __init__(
        self,
        docker: Docker,
        network,
        target_host: str,
        target_port: int,
        socket_dir: Path,
        labels: Mapping[str, str],
    ):
        if os.getuid() == 0 or not 1 <= target_port <= 65535:
            raise ValueError("Invalid relay configuration")
        self.docker = docker
        self.network = network if isinstance(network, str) else network.internal
        self.target_host = target_host
        self.target_port = target_port
        self.socket_dir = socket_dir
        self.socket_path = socket_dir / ("pv-" + uuid4().hex[:12] + ".sock")
        if len(os.fsencode(self.socket_path)) >= 100:
            raise ValueError("Socket path too long")
        self.labels = dict(labels)
        self.labels["role"] = "preview"
        self.name = "preview-" + uuid4().hex
        self.container: str | None = None

    def start(self):
        if self.container is not None:
            return self
        image = ensure_image(self.docker)
        try:
            created = self.docker.run(
                "run",
                "--pull",
                "never",
                "-d",
                "--name",
                self.name,
                *self.docker.labels(**self.labels),
                "--network",
                self.network,
                *HARDENING,
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--mount",
                f"type=bind,src={self.socket_dir.resolve()},dst=/relay",
                image,
                "python",
                "-I",
                "-u",
                "-c",
                SCRIPT,
                "/relay/" + self.socket_path.name,
                self.target_host,
                str(self.target_port),
            )
            self.container = created.stdout.decode().strip()
            deadline = time.monotonic() + 5
            while not self.socket_path.exists():
                if time.monotonic() >= deadline:
                    raise DockerError("docker_failed")
                time.sleep(0.02)
            return self
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        owned = self.docker.owned("container", role="preview")
        if self.container in owned:
            self.docker.run("rm", "-f", self.container)
        elif self.container is None:
            for identifier in owned:
                if (
                    self.docker.run("inspect", "--format", "{{.Name}}", identifier).stdout.strip()
                    == ("/" + self.name).encode()
                ):
                    self.docker.run("rm", "-f", identifier)
        self.container = None
        self.socket_path.unlink(missing_ok=True)
