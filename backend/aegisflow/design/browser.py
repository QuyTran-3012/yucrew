"""Kiểm tra dữ liệu thô do trình duyệt tạo."""

import hashlib
import json
import logging
import os
import re
import stat
import struct
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from aegisflow.contracts.base import Contract
from aegisflow.design.app_server import AppServer
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import KeyParts, parse_key
from aegisflow.design.ui_config import UiConfig, UiStep
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.runtime.dependencies import Dependencies
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.sandbox import Limits, Snapshot

log = logging.getLogger("aegisflow.design")

_RESULT_LIMIT = 2 * 1024 * 1024
_IMAGE_LIMIT = 8 * 1024 * 1024


def _read(directory: Path, name: str, limit: int) -> bytes:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        item = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            info = os.fstat(item)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ValueError("invalid_file")
            chunks = bytearray()
            while len(chunks) <= limit:
                chunk = os.read(item, min(65536, limit + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
            if len(chunks) > limit:
                raise ValueError("too_large")
            return bytes(chunks)
        finally:
            os.close(item)
    finally:
        os.close(fd)


def capture_defaults() -> tuple[float, str]:
    """Đọc giá trị cố định từ mã chụp do hệ thống quản lý."""
    script = (Path(__file__).resolve().parents[3] / "deploy/runtime/browser/capture.cjs").read_text()
    scale = re.search(r"deviceScaleFactor:\s*([0-9.]+)", script)
    motion = re.search(r"reducedMotion:\s*'([^']+)'", script)
    if scale is None or motion is None:
        raise DesignRejected("baseline_environment_mismatch")
    return float(scale.group(1)), motion.group(1)


def png_dimensions(image: bytes) -> tuple[int, int]:
    """Kiểm header và trần tài nguyên trước khi dùng ảnh."""
    if not 33 <= len(image) <= _IMAGE_LIMIT or image[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError("invalid_png")
    width, height = struct.unpack(">II", image[16:24])
    if not width or not height or width * height > 40_000_000:
        raise ValueError("invalid_dimensions")
    return width, height


def read_results(directory: Path, keys: tuple[str, ...]) -> tuple[tuple[dict[str, Any], bytes | None], ...]:
    """Đọc file thường, giới hạn kích thước và xác minh ảnh."""
    try:
        results = json.loads(_read(directory, "result.json", _RESULT_LIMIT))
        if not isinstance(results, list) or len(results) != len(keys):
            raise ValueError("invalid_results")
        allowed = {"result.json"}
        output = []
        for index, (key, result) in enumerate(zip(keys, results, strict=True)):
            if not isinstance(result, dict) or result.get("key") != key:
                raise ValueError("invalid_key")
            screenshot = result.get("screenshot")
            image = None
            if screenshot is not None:
                if not isinstance(screenshot, dict) or screenshot.get("file") != f"{index}.png":
                    raise ValueError("invalid_name")
                digest = screenshot.get("sha256")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError("invalid_digest")
                allowed.add(f"{index}.png")
                image = _read(directory, f"{index}.png", _IMAGE_LIMIT)
                if hashlib.sha256(image).hexdigest() != digest:
                    raise ValueError("invalid_digest")
                png_dimensions(image)
            output.append((result, image))
        if set(os.listdir(directory)) != allowed:
            raise ValueError("unexpected_file")
        return tuple(output)
    except (OSError, ValueError, TypeError, UnicodeError, json.JSONDecodeError) as error:
        # Chỉ ghi loại lỗi và mã cố định, không ghi nội dung trang.
        code = str(error) if re.fullmatch(r"[a-z_]{1,40}", str(error)) else type(error).__name__
        log.warning("browser_result %s", code)
        raise DesignRejected("browser_result_invalid") from None


class Visit(Contract):
    key: str
    status: str
    http_status: int | None = None
    final_path: str | None = None
    unstable: bool = False
    console_errors: tuple[str, ...] = ()
    request_errors: tuple[dict[str, Any], ...] = ()
    axe: tuple[dict[str, Any], ...] = ()
    steps: tuple[dict[str, Any], ...] = ()
    screenshot: bytes | None = None


def visit(
    docker: Docker,
    image: str,
    config: UiConfig,
    keys: tuple[str, ...],
    *,
    snapshot: Snapshot,
    app_image: str,
    limits: Limits,
    deadline_s: float,
    steps: Mapping[str, tuple[UiStep, ...]] = {},
    dependencies: Dependencies | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> tuple[Visit, ...]:
    """Chụp các trạng thái trong mạng và thư mục riêng."""
    if len(keys) > 64:
        raise DesignRejected("ui_matrix_too_large")
    groups: dict[tuple[tuple[str, str], ...], list[tuple[str, KeyParts]]] = {}
    try:
        if len(set(keys)) != len(keys):
            raise ValueError
        for key in keys:
            parts = parse_key(key)
            state = config.states[parts.state]
            width, height = (int(x) for x in parts.viewport.split("x"))
            if width <= 0 or height <= 0 or width * height > 40_000_000:
                raise ValueError
            groups.setdefault(tuple(sorted(state.env.items())), []).append((key, parts))
    except (KeyError, ValueError):
        raise DesignRejected("ui_key_invalid") from None
    end = time.monotonic() + deadline_s
    visits: dict[str, Visit] = {}

    def remaining() -> float:
        if stop():
            raise AdapterStopped()
        value = end - time.monotonic()
        if value <= 0:
            raise DesignRejected("browser_timeout")
        return value

    class DeadlineDocker(Docker):
        def __init__(self) -> None:
            super().__init__(docker.install_id)

        def run(
            self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True
        ) -> subprocess.CompletedProcess[bytes]:
            return docker.run(*args, stdin=stdin, timeout=min(timeout, remaining()), check=check)

    def remove_browser(labels: dict[str, str]) -> None:
        # Một lệnh cho mọi hộp để Docker xóa song song; -v vì ổ ẩn danh mất dấu khi hộp đã xóa.
        if containers := docker.owned("container", **labels):
            docker.run("rm", "-f", "-v", *containers, check=False)

    for env, group in groups.items():
        run_id = uuid4().hex
        network = "visit-" + run_id
        labels = {"visit": run_id}
        stopped = threading.Event()
        watcher_done = threading.Event()

        def watch_stop(
            done: threading.Event = watcher_done,
            killed: threading.Event = stopped,
            visit_labels: dict[str, str] = labels,
        ) -> None:
            requested = False
            while not done.wait(0.05):
                if not requested:
                    try:
                        requested = stop()
                    except Exception:
                        requested = True
                if requested:
                    killed.set()
                    # Docker lỗi một lần thì vòng sau dọn tiếp; luồng này không được chết giữa chừng.
                    with suppress(DockerError):
                        remove_browser(visit_labels)

        watcher = threading.Thread(target=watch_stop, name="design-visit-stop", daemon=True)
        watcher.start()
        try:
            remaining()
            NetworkPool().create(DeadlineDocker(), network, internal=True, labels=labels)
            with tempfile.TemporaryDirectory(prefix="visit-") as temporary:
                root = Path(temporary)
                root.chmod(0o755)
                job, out = root / "job", root / "out"
                job.mkdir(mode=0o755)
                out.mkdir(mode=0o777)
                job.chmod(0o755)
                out.chmod(0o777)
                with AppServer(
                    docker,
                    config,
                    snapshot,
                    env=dict(env),
                    network=network,
                    image=app_image,
                    limits=limits,
                    deadline_s=remaining(),
                    dependencies=dependencies,
                    visit_label=run_id,
                ) as app:
                    with ExitStack() as cleanup:
                        cleanup.callback(remove_browser, labels)
                        cases = []
                        for key, parts in group:
                            state = config.states[parts.state]
                            width, height = (int(x) for x in parts.viewport.split("x"))
                            query = urlencode(dict(state.query))
                            cases.append(
                                {
                                    "key": key,
                                    "path": parts.route + ("?" + query if query else ""),
                                    "expect_path": parts.route,
                                    "width": width,
                                    "height": height,
                                    "locale": parts.locale,
                                    "theme": parts.theme,
                                    "ready": state.ready.model_dump(exclude_none=True),
                                    "network": [
                                        rule.model_dump(by_alias=True, exclude_none=True, mode="json")
                                        for rule in state.network
                                    ],
                                    "steps": [
                                        step.model_dump(exclude_none=True, mode="json")
                                        for step in steps.get(key, ())
                                    ],
                                }
                            )
                        (job / "job.json").write_text(
                            json.dumps(
                                {
                                    "origin": app.origin,
                                    "timezone": config.timezone,
                                    "now": config.now.isoformat(),
                                    "deadline_ms": max(1000, int((remaining() - 2) * 1000)),
                                    "cases": cases,
                                }
                            )
                        )
                        # Hộp đọc bằng người dùng khác; worker thường chạy với umask 077.
                        (job / "job.json").chmod(0o644)
                        container = (
                            docker.run(
                                "create",
                                "--pull",
                                "never",
                                *docker.labels(role="browser", **labels),
                                "--network",
                                network,
                                "--read-only",
                                "--user",
                                "10001:10001",
                                "--cap-drop",
                                "ALL",
                                "--security-opt",
                                "no-new-privileges",
                                "--tmpfs",
                                "/tmp:rw,nosuid,nodev",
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
                                "--mount",
                                f"type=bind,src={job},dst=/job,readonly",
                                "--mount",
                                f"type=bind,src={out},dst=/out",
                                "--entrypoint",
                                "/usr/local/bin/node",
                                image,
                                "/opt/browser/capture.cjs",
                                timeout=remaining(),
                            )
                            .stdout.decode()
                            .strip()
                        )
                        try:
                            result = docker.run("start", "-a", container, timeout=remaining(), check=False)
                        except DockerError as error:
                            if stopped.is_set() or stop():
                                raise AdapterStopped() from None
                            if error.code == "docker_timeout":
                                raise DesignRejected("browser_timeout") from None
                            raise DesignRejected("browser_result_invalid") from None
                        if result.returncode:
                            if stopped.is_set() or stop():
                                raise AdapterStopped()
                            log.warning("browser_exit %s", result.returncode)
                            raise DesignRejected("browser_result_invalid")
                        for (data, screenshot), (key, _) in zip(
                            read_results(out, tuple(k for k, _ in group)), group, strict=True
                        ):
                            try:
                                fields = {
                                    name: data[name]
                                    for name in Visit.model_fields
                                    if name in data and name != "screenshot"
                                }
                                if fields.get("final_path") == "":
                                    fields["final_path"] = None
                                visits[key] = Visit.model_validate({**fields, "screenshot": screenshot})
                            except (ValueError, TypeError):
                                raise DesignRejected("browser_result_invalid") from None
        except DesignRejected:
            if stopped.is_set() or stop():
                raise AdapterStopped() from None
            raise
        except DockerError as error:
            if stopped.is_set() or stop():
                raise AdapterStopped() from None
            if error.code == "docker_timeout":
                raise DesignRejected("browser_timeout") from None
            raise
        finally:
            watcher_done.set()
            watcher.join()
            remove_browser(labels)
            for identifier in docker.owned("network", **labels):
                docker.run("network", "rm", identifier, check=False)
    return tuple(visits[key] for key in keys)
