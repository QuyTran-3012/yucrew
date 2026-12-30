"""Image và cấu hình container điều khiển."""

import hashlib
import io
import tarfile
from pathlib import Path
from typing import Annotated

from pydantic import Field

from aegisflow.contracts.base import Contract
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.profiles import CODEX_TOOL_HOST, companion_of
from aegisflow.runtime.sandbox import Name


class ControlSpec(Contract):
    install_id: Name
    attempt_id: Name
    request_id: Name
    image: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    network: Name
    uid: Annotated[int, Field(gt=0)]
    gid: Annotated[int, Field(ge=0)]
    stop_timeout: Annotated[int, Field(ge=0)]
    run_dir: Path
    state_dir: Path
    home_dir: Path
    cli_path: Path
    token_path: Path | None = None
    login_dir: Path | None = None

    def argv(self) -> tuple[str, ...]:
        args = (
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,mode=1777",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{self.uid}:{self.gid}",
            "--cpus",
            "2",
            "--memory",
            "4g",
            "--memory-swap",
            "4g",
            "--pids-limit",
            "256",
            "--network",
            self.network,
            "--stop-timeout",
            str(self.stop_timeout),
        )
        mounts = (
            (self.run_dir, "/run/aegis", True),
            (self.state_dir, "/state", False),
            (self.home_dir, "/home/agent", False),
            (self.cli_path, "/opt/cli/cli", True),
        )
        tool_host = companion_of(self.cli_path)
        if tool_host is not None:
            mounts += ((tool_host, f"/opt/cli/{CODEX_TOOL_HOST}", True),)
        if self.login_dir is not None:
            if self.token_path is not None:
                raise ValueError("credential_invalid")
            mounts += ((self.login_dir, "/login", False),)
        if self.token_path is not None:
            mounts += ((self.token_path, "/run/secret/token", True),)
        for source, destination, readonly in mounts:
            if (
                not source.is_absolute()
                or "," in str(source)
                or any(p.is_symlink() for p in (source, *source.parents))
            ):
                raise ValueError("invalid bind source")
            args += (
                "--mount",
                f"type=bind,src={source},dst={destination}" + (",readonly" if readonly else ""),
            )
        return (
            *args,
            *Docker(self.install_id).labels(
                attempt=self.attempt_id, request=self.request_id, role="controller"
            ),
            self.image,
        )


def ensure_control_image(docker: Docker) -> str:
    root = Path(__file__).resolve().parents[3]
    files = {
        "Dockerfile": root / "deploy/runtime/controller.Dockerfile",
        "supervisor.py": Path(__file__).with_name("supervisor.py"),
        "spool.py": Path(__file__).with_name("spool.py"),
    }
    contents = {name: path.read_bytes() for name, path in files.items()}
    digest = hashlib.sha256()
    for name, data in contents.items():
        digest.update(name.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    tag = "aegisflow-controller:" + digest.hexdigest()
    result = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    if result.returncode:
        base = contents["Dockerfile"].splitlines()[0].decode().split()[1]
        docker.run("image", "inspect", base)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name, data in contents.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        docker.run(
            "build",
            "--network",
            "none",
            *docker.labels(role="controller-image"),
            "--tag",
            tag,
            "-",
            stdin=buffer.getvalue(),
            timeout=120,
        )
        result = docker.run("image", "inspect", "--format", "{{.Id}}", tag)
    identifier = result.stdout.decode().strip()
    if len(identifier) != 71 or not identifier.startswith("sha256:"):
        raise DockerError("docker_failed")
    return identifier
