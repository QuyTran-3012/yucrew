"""Gọi Docker CLI, giới hạn output và che lỗi gốc."""

import os
import re
import subprocess
import sys
import tarfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Literal

CAP = 1024 * 1024
DockerCode = Literal["docker_unavailable", "docker_timeout", "docker_failed"]


class DockerError(Exception):
    def __init__(self, code: DockerCode):
        self.code = code
        super().__init__(code)


def capture(
    argv: tuple[str, ...],
    stdin: bytes | None,
    timeout: float,
    *,
    env: Mapping[str, str] | None = None,
    minimal_env: bool = False,
) -> tuple[subprocess.CompletedProcess[bytes], bool, bool]:
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={
                **(
                    {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent"}
                    if minimal_env
                    else os.environ
                ),
                **(env or {}),
                **({"DOCKER_BUILDKIT": "0"} if argv[:2] == ("docker", "build") else {}),
            },
        )
    except OSError:
        raise DockerError("docker_unavailable") from None
    buffers = (bytearray(), bytearray())
    clipped = [False, False]
    totals = [0, 0]

    def drain(pipe, index: int) -> None:
        with pipe:
            while chunk := pipe.read(65536):
                totals[index] += len(chunk)
                buffers[index].extend(chunk)
                if len(buffers[index]) > CAP:
                    clipped[index] = True
                    del buffers[index][256 * 1024 : len(buffers[index]) - 768 * 1024]

    def feed() -> None:
        assert process.stdin is not None
        try:
            with process.stdin:
                process.stdin.write(stdin or b"")
        except (BrokenPipeError, OSError):
            pass

    threads = [
        threading.Thread(target=drain, args=(pipe, i), daemon=True)
        for i, pipe in enumerate((process.stdout, process.stderr))
    ]
    if stdin is not None:
        threads.append(threading.Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for thread in threads:
            thread.join(2)
    if any(thread.is_alive() for thread in threads):
        raise DockerError("docker_timeout")

    def render(index: int) -> bytes:
        data = buffers[index]
        if not clipped[index]:
            return bytes(data)
        head = 256 * 1024
        omitted = totals[index] - CAP
        while True:
            marker = f"\n[... {omitted} bytes omitted ...]\n".encode()
            new_omitted = totals[index] - CAP + len(marker)
            if new_omitted == omitted:
                break
            omitted = new_omitted
        return bytes(data[:head]) + marker + bytes(data[head + len(marker) :])

    return (
        subprocess.CompletedProcess(argv, process.returncode, render(0), render(1)),
        any(clipped),
        timed_out,
    )


class Docker:
    minimal_env = False

    def __init__(self, install_id: str):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", install_id):
            raise ValueError("Invalid install id")
        self.install_id = install_id

    def run(
        self, *args: str, stdin: bytes | None = None, timeout: float = 30, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        # Mọi container chỉ dùng image có sẵn trên máy, không bao giờ tự tải về.
        if args[0] in ("run", "create") and "--pull" not in args:
            args = (args[0], "--pull", "never", *args[1:])
        result, _, timed_out = (
            capture(("docker", *args), stdin, timeout, minimal_env=True)
            if self.minimal_env
            else capture(("docker", *args), stdin, timeout)
        )
        if timed_out:
            raise DockerError("docker_timeout")
        if check and result.returncode:
            raise DockerError("docker_failed")
        return result

    def labels(self, **kv: str) -> list[str]:
        if "install" in kv and kv.pop("install") != self.install_id:
            raise ValueError("Invalid install label")
        return [
            part
            for key, value in (("install", self.install_id), *kv.items())
            for part in ("--label", f"aegisflow.{key}={value}")
        ]

    def owned(self, kind: str, **kv: str) -> tuple[str, ...]:
        commands = {
            "container": ("ps", "-aq", "--no-trunc"),
            "network": ("network", "ls", "-q"),
            "volume": ("volume", "ls", "-q"),
        }
        if kind not in commands:
            raise ValueError("Invalid object kind")
        filters = [
            part
            for key, value in (("install", self.install_id), *kv.items())
            for part in ("--filter", f"label=aegisflow.{key}={value}")
        ]
        result = self.run(*commands[kind], *filters)
        return tuple(result.stdout.decode().split())


@contextmanager
def stream(args: tuple[str, ...], *, stdin=None, stdout=None, timeout: float = 600):
    """Mở một đầu pipe của docker và luôn kết thúc client đúng hạn."""
    if (stdin is None) == (stdout is None):
        raise ValueError("Chọn đúng một pipe")
    try:
        process = subprocess.Popen(
            ("docker", *args),
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if stdout is not None else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise DockerError("docker_unavailable") from None
    pipe = process.stdin if stdin is not None else process.stdout
    assert pipe is not None
    timed_out = threading.Event()

    def stop() -> None:
        if process.poll() is None:
            timed_out.set()
            process.kill()

    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    try:
        try:
            yield pipe
        except (OSError, tarfile.TarError):
            raise DockerError("docker_failed") from None
    except BaseException:
        if not timed_out.is_set():
            process.kill()
        raise
    finally:
        try:
            pipe.close()
        except OSError:
            pass
        process.wait()
        timer.cancel()
        if timed_out.is_set():
            raise DockerError("docker_timeout")
        elif process.returncode and sys.exc_info()[0] is None:
            raise DockerError("docker_failed")
