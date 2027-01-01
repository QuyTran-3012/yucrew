import grp
import hashlib
import os
import pwd
import re
import stat
from collections.abc import Callable
from pathlib import Path

from aegisflow.contracts.base import Contract, Sha256

CODEX_TOOL_HOST = "codex-code-mode-host"
LINUX_CLAUDE_TOOLS = (
    "mcp__broker__read_file",
    "mcp__broker__run_command",
    "mcp__broker__submit_output",
    "mcp__broker__write_file",
)


class Profile(Contract):
    id: str
    cli: str
    version: str
    os: str
    backend: str
    binary_sha256: Sha256
    tools: tuple[str, ...]
    model_hosts: tuple[str, ...]


class BinaryIdentity(Contract):
    path: str
    sha256: Sha256
    version: str


class IsolationReport(Contract):
    profile_id: str
    cli_version: str
    os: str
    backend: str
    binary_sha256: Sha256
    status: str
    tools: tuple[str, ...]


class Capabilities(Contract):
    tools: tuple[str, ...]
    model_hosts: tuple[str, ...]


class ProfileRejected(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _private_group(info: os.stat_result) -> bool:
    """Ubuntu cho mỗi người một nhóm riêng và umask 002, nên npm cài file 775: nhóm đó vẫn chỉ là chủ file."""
    if info.st_gid != info.st_uid:
        return False
    try:
        owner = pwd.getpwuid(info.st_uid)
        return owner.pw_gid == info.st_gid and set(grp.getgrgid(info.st_gid).gr_mem) <= {owner.pw_name}
    except KeyError:
        # Worker trong container không có danh sách người dùng của máy.
        return True


def companion_of(path: Path) -> Path | None:
    """Codex gọi mọi công cụ qua chương trình thứ hai nằm cạnh nó; thiếu nó thì model không làm gì được."""
    other = path.with_name(CODEX_TOOL_HOST)
    return other if other.is_file() else None


def _file_digest(path: Path) -> str:
    with path.open("rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & stat.S_IWOTH
            or (info.st_mode & stat.S_IWGRP and not _private_group(info))
        ):
            raise ValueError("binary_unsafe")
        if info.st_uid not in (0, os.getuid()):
            raise ValueError("binary_unsafe")
        digest = hashlib.sha256()
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def binary_digest(path: Path) -> str:
    """Chứng nhận phủ cả hai file: đổi hay thêm file đi kèm cũng phải chứng nhận lại."""
    main = _file_digest(path)
    other = companion_of(path)
    if other is None:
        return main
    if other.is_symlink():
        raise ValueError("binary_unsafe")
    return hashlib.sha256(f"{main}:{_file_digest(other)}".encode()).hexdigest()


def inspect_binary(
    path: str | Path, run_version: Callable[[str], str], *, expected_sha256: str | None = None
) -> BinaryIdentity:
    """So hash trước khi chạy file: file lạ không được thực thi dù chỉ để hỏi phiên bản."""
    resolved = Path(path).resolve(strict=True)
    digest = binary_digest(resolved)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ProfileRejected("binary_changed")
    return BinaryIdentity(path=str(resolved), sha256=digest, version=run_version(str(resolved)))


def negotiate(
    binary: BinaryIdentity,
    profile: Profile,
    offered_tools: tuple[str, ...] | None,
    report: IsolationReport | None,
) -> Capabilities:
    if (
        profile.id not in {"claude-linux", "codex-linux"}
        or profile.cli != ("codex" if profile.id == "codex-linux" else "claude")
        or report is None
        or report.status != "certified"
        or (report.profile_id, report.os, report.backend) != (profile.id, profile.os, profile.backend)
        or profile.os != "linux"
    ):
        raise ProfileRejected("profile_not_certified")
    if binary.sha256 != profile.binary_sha256 or report.binary_sha256 != profile.binary_sha256:
        raise ProfileRejected("binary_changed")
    if binary.version != profile.version or report.cli_version != profile.version:
        raise ProfileRejected("version_changed")
    if sorted(report.tools) != sorted(profile.tools):
        raise ProfileRejected("tools_changed")
    if offered_tools is None:
        if profile.id != "codex-linux":
            raise ProfileRejected("tools_changed")
    elif sorted(offered_tools) != sorted(profile.tools):
        optional = "mcp__broker__code_map"
        if optional not in profile.tools or sorted(offered_tools) != sorted(
            tool for tool in profile.tools if tool != optional
        ):
            raise ProfileRejected("tools_changed")
    return Capabilities(
        tools=offered_tools if offered_tools is not None else profile.tools, model_hosts=profile.model_hosts
    )


def known_profiles() -> dict[str, str | None]:
    return {
        "claude-linux": None,
        "codex-linux": None,
        "claude-windows": "Chưa được chứng nhận",
        "claude-wsl2": "Chưa được chứng nhận",
        "agy-linux": "Chưa được chứng nhận",
    }


def cli_version(output: str) -> str:
    """Đọc phiên bản dạng số chung của cả hai CLI."""
    match = re.search(r"(?<![0-9])([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])", output)
    if match is None:
        raise ValueError("version_invalid")
    return match[1]
