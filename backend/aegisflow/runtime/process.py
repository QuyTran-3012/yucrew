"""Tìm theo nhãn và đối soát việc kết thúc container của attempt."""

import json
import subprocess
import threading
import time
from typing import Literal

from aegisflow.contracts.base import Contract
from aegisflow.runtime.docker import Docker, DockerError


class ProcessIdentity(Contract):
    attempt_id: str
    container_id: str
    started_at: str


class ExtinctionReceipt(Contract):
    extinction: Literal["confirmed", "unknown"]
    survivors: int
    exit_code: int | None


def bounded_run(docker: Docker, *args: str, timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Không để pipe của tiến trình con giữ luồng phục hồi quá hạn."""
    ready = threading.Event()
    result: list[subprocess.CompletedProcess[bytes] | DockerError] = []

    def invoke() -> None:
        try:
            result.append(docker.run(*args, timeout=timeout))
        except DockerError as error:
            result.append(error)
        except Exception:
            result.append(DockerError("docker_failed"))
        finally:
            ready.set()

    threading.Thread(target=invoke, daemon=True).start()
    if not ready.wait(timeout):
        raise DockerError("docker_timeout")
    value = result[0]
    if isinstance(value, DockerError):
        raise value
    return value


def _listing(docker: Docker, attempt_id: str, timeout: float) -> tuple[str, ...]:
    identifiers: list[str] = []
    deadline = time.monotonic() + timeout
    for role in ("controller", "sandbox"):
        left = deadline - time.monotonic()
        if left <= 0:
            raise DockerError("docker_timeout")
        result = bounded_run(
            docker,
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            f"label=aegisflow.install={docker.install_id}",
            "--filter",
            f"label=aegisflow.attempt={attempt_id}",
            "--filter",
            f"label=aegisflow.role={role}",
            timeout=left,
        )
        identifiers.extend(result.stdout.decode().split())
    return tuple(identifiers)


def _inspect(docker: Docker, attempt_id: str, identifier: str, timeout: float):
    try:
        obj = json.loads(bounded_run(docker, "inspect", identifier, timeout=timeout).stdout)[0]
        labels = obj["Config"]["Labels"]
        if (
            obj["Id"] != identifier
            or labels.get("aegisflow.install") != docker.install_id
            or labels.get("aegisflow.attempt") != attempt_id
            or labels.get("aegisflow.role") not in ("controller", "sandbox")
        ):
            raise DockerError("docker_failed")
        identity = ProcessIdentity(
            attempt_id=attempt_id, container_id=identifier, started_at=obj["State"]["StartedAt"]
        )
        return identity, obj["State"], labels["aegisflow.role"]
    except (ValueError, KeyError, IndexError, TypeError, UnicodeError):
        raise DockerError("docker_failed") from None


def find(docker: Docker, attempt_id: str) -> tuple[ProcessIdentity, ...]:
    deadline = time.monotonic() + 5
    identifiers = _listing(docker, attempt_id, deadline - time.monotonic())
    found = []
    for identifier in identifiers:
        left = deadline - time.monotonic()
        if left <= 0:
            raise DockerError("docker_timeout")
        found.append(_inspect(docker, attempt_id, identifier, left)[0])
    return tuple(found)


def terminate(docker: Docker, attempt_id: str, deadline_s: float) -> ExtinctionReceipt:
    """Chỉ xác nhận khi Docker trả danh sách rỗng; không tin id đã lưu."""
    deadline = time.monotonic() + max(0, deadline_s)
    survivors = 0
    exit_code = None
    recorded: dict[str, ProcessIdentity] = {}
    changed: set[str] = set()

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise DockerError("docker_timeout")
        return min(value, 5)

    failures = 0
    while not changed:
        try:
            identifiers = _listing(docker, attempt_id, remaining())
            survivors = len(identifiers)
            if not identifiers:
                return ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=exit_code)
            for identifier in identifiers:
                identity, state, role = _inspect(docker, attempt_id, identifier, remaining())
                previous = recorded.setdefault(identifier, identity)
                if previous != identity:
                    changed.add(identifier)
                if identifier in changed:
                    continue
                for command in (("stop", "-t", "0"), ("kill",), ("rm",)):
                    actual, state, role = _inspect(docker, attempt_id, identifier, remaining())
                    if actual != identity:
                        changed.add(identifier)
                        break
                    if command[0] == "kill" and not state["Running"]:
                        continue
                    if role == "controller" and state["Status"] == "exited":
                        exit_code = state["ExitCode"]
                    try:
                        # Dành thời gian cho kill và lần liệt kê xác nhận cuối.
                        if command[0] == "stop" and role == "sandbox":
                            continue  # không có gì cần lưu, kill ngay
                        if command[0] == "stop":
                            bounded_run(
                                docker,
                                "stop",
                                "-t",
                                "4",
                                identifier,
                                timeout=min(remaining(), max(0.01, (deadline - time.monotonic()) / 3)),
                            )
                        else:
                            bounded_run(docker, *command, identifier, timeout=remaining())
                    except DockerError:
                        if command[0] == "rm":
                            break
            failures = 0
        except DockerError as error:
            # Một câu trả lời chậm, hay container biến mất giữa hai câu hỏi, chưa nói lên điều gì: hỏi lại.
            # Docker hỏng hẳn thì thôi sớm.
            failures += error.code != "docker_timeout"
            if failures > 3 or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    return ExtinctionReceipt(extinction="unknown", survivors=survivors, exit_code=exit_code)
