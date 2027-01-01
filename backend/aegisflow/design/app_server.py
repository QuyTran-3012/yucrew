"""Dựng và chạy ứng dụng trong mạng cô lập."""

import re
import time
from collections.abc import Mapping
from uuid import uuid4

from aegisflow.context.projection import mask_secrets
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import UiConfig
from aegisflow.runtime.dependencies import Dependencies, dependency_mount
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Limits, Snapshot, ensure_image

_COPY = "require('fs').cpSync('/checkout','/workspace',{recursive:true,verbatimSymlinks:true})"
_PROBE = """const [port,path]=process.argv.slice(1);
const r=require('http').get({host:'127.0.0.1',port,path,timeout:1000},a=>process.exit(a.statusCode<500?0:1));
r.on('timeout',()=>process.exit(1)); r.on('error',()=>process.exit(1));
"""

_DETAIL_CHARS = 4000


def _tail(*streams: bytes) -> str:
    """Cuối log của ứng dụng, để agent sửa biết hỏng vì gì."""
    # Bỏ mã màu trước khi che: mã màu chen giữa một khóa làm bộ dò không nhận ra.
    raw = re.sub(
        rb"\x1b\[[0-9;?]*[A-Za-z]", b"", b"\n".join(item.strip() for item in streams if item.strip())
    )
    return mask_secrets(raw).decode("utf-8", errors="replace")[-_DETAIL_CHARS:].strip()


def node_image(docker: Docker) -> str:
    """Image Node được dựng từ Dockerfile của runtime."""
    return ensure_image(docker, "node.Dockerfile")


class AppServer:
    def __init__(
        self,
        docker: Docker,
        config: UiConfig,
        snapshot: Snapshot,
        *,
        env: Mapping[str, str],
        network: str,
        image: str,
        limits: Limits,
        deadline_s: float,
        dependencies: Dependencies | None = None,
        visit_label: str | None = None,
    ):
        self.docker, self.config, self.snapshot = docker, config, snapshot
        self.env, self.network, self.image, self.limits = dict(env), network, image, limits
        self.deadline_s = deadline_s
        self.dependencies = dependencies
        self.visit_label = visit_label
        self.origin = f"http://app.internal:{config.port}"
        self.volume: str | None = None
        # Nhãn riêng của lượt này: lệnh tạo bị cắt giữa chừng vẫn tìm lại được để dọn.
        self.run_id = uuid4().hex
        self.deadline = 0.0

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def _run(self, *args: str, check: bool = True):
        return self.docker.run(*args, timeout=self._remaining(), check=check)

    def _flags(self) -> tuple[str, ...]:
        limits = self.limits
        return (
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
            "--log-opt",
            "max-size=1m",
            "--log-opt",
            "max-file=1",
        )

    def _create(self, *args: str) -> str:
        labels = self.docker.labels(
            role="app-server", app=self.run_id, **({"visit": self.visit_label} if self.visit_label else {})
        )
        return self._run("create", *labels, *self._flags(), *args).stdout.decode().strip()

    def _dependency_mount(self) -> tuple[str, ...]:
        return ("--mount", dependency_mount(self.dependencies)) if self.dependencies is not None else ()

    def __enter__(self) -> "AppServer":
        self.deadline = time.monotonic() + self.deadline_s
        phase = "app_build_failed"
        try:
            self.volume = (
                self._run("volume", "create", *self.docker.labels(role="app-build", app=self.run_id))
                .stdout.decode()
                .strip()
            )
            mount = f"type=volume,src={self.volume},dst=/workspace"
            copy = self._create(
                "--network",
                "none",
                "--mount",
                mount,
                "--mount",
                f"type=volume,src={self.snapshot.volume},dst=/checkout,readonly",
                "--entrypoint",
                "node",
                self.image,
                "-e",
                _COPY,
            )
            self._run("start", "-a", copy)
            build = self._create(
                "--network",
                "none",
                "--mount",
                mount,
                "--workdir",
                "/workspace",
                *self._dependency_mount(),
                "--entrypoint",
                self.config.build[0],
                self.image,
                *self.config.build[1:],
            )
            built = self._run("start", "-a", build, check=False)
            if built.returncode:
                raise DesignRejected(phase, _tail(built.stdout, built.stderr))
            # Hai hộp đã xong việc; dọn trước khi chụp để Stop chỉ còn thu hồi app và browser.
            self._run("rm", "-v", copy, build)
            phase = "app_not_ready"
            environment = {**self.env, "HOST": "0.0.0.0", "PORT": str(self.config.port)}
            env_args = tuple(item for k, v in environment.items() for item in ("--env", f"{k}={v}"))
            app = self._create(
                "--network",
                self.network,
                "--network-alias",
                "app.internal",
                "--mount",
                mount,
                "--workdir",
                "/workspace",
                *self._dependency_mount(),
                *env_args,
                "--entrypoint",
                self.config.start[0],
                self.image,
                *self.config.start[1:],
            )
            self._run("start", app)
            while True:
                status = self._run("inspect", "-f", "{{.State.Running}}", app).stdout.decode().strip()
                if status != "true":
                    logs = self._run("logs", "--tail", "60", app, check=False)
                    raise DesignRejected("app_exited", _tail(logs.stdout, logs.stderr))
                result = self._run(
                    "exec",
                    app,
                    "node",
                    "-e",
                    _PROBE,
                    str(self.config.port),
                    self.config.ready_path,
                    check=False,
                )
                if result.returncode == 0:
                    return self
                time.sleep(min(0.1, self._remaining()))
        except (TimeoutError, DockerError):
            self.close()
            raise DesignRejected(phase) from None
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        # Luồng dừng có thể đang xóa cùng hộp: Docker trả về ngay khi hộp chưa mất, volume còn bị giữ.
        for _ in range(100):
            if not (containers := self.docker.owned("container", app=self.run_id)):
                break
            self.docker.run("rm", "-f", "-v", *containers, check=False)
            time.sleep(0.05)
        for volume in self.docker.owned("volume", app=self.run_id):
            self.docker.run("volume", "rm", volume, check=False)
        self.volume = None

    def __exit__(self, *exc: object) -> None:
        self.close()
