"""Khởi động worker Ubuntu; bí mật chỉ truyền bằng bind mount chỉ đọc."""

import argparse
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from aegisflow.runtime.profiles import companion_of

_SOCKET = Path("/var/run/docker.sock")
_FILES = frozenset({"DATABASE_URL_FILE", "KEY_FILE"})
_TOOLS = frozenset(
    {
        "CLAUDE_PATH",
        "CODEX_PATH",
        "LIBRARY_TOOLS",
        "GITLEAKS_PATH",
        "SEMGREP_VENV",
        "BROWSER_CHROME",
        "BROWSER_NODE",
        "BROWSER_PLAYWRIGHT",
        "BROWSER_AXE",
    }
)
_VALUES = frozenset(
    {
        "DATA_DIR",
        "DIAGRAM_IMAGE",
        "EXECUTION",
        "GITHUB",
        "MERGE",
        "BOOTSTRAP",
        "DEPENDENCIES",
        "KNOWLEDGE",
        "LIBRARY",
        "CLAUDE_MODEL_CHEAP",
        "CLAUDE_MODEL_STRONG",
        "CODEX_MODEL_CHEAP",
        "CODEX_MODEL_STRONG",
        "PROJECT_DAY_TOKENS",
        "GLOBAL_DAY_TOKENS",
        "TIMEZONE",
        "BROWSER_FONTS",
        "SKILL_ROOTS",
    }
)


def _path(value: str) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or any(c in value for c in ",\n\r\x00")
        or any(p.is_symlink() for p in (path, *path.parents))
    ):
        raise ValueError("worker_path_invalid")
    return path


def read_configuration(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not value or key in values:
            raise ValueError("worker_config_invalid")
        values[key] = value
    return values


def socket_group() -> int:
    try:
        info = _SOCKET.stat()
        if not stat.S_ISSOCK(info.st_mode) or not os.access(_SOCKET, os.R_OK | os.W_OK):
            raise ValueError("worker_socket_unusable")
        result = subprocess.run(
            ("docker", "info"),
            capture_output=True,
            timeout=10,
            env={"PATH": os.defpath, "DOCKER_HOST": "unix:///var/run/docker.sock"},
        )
        if result.returncode:
            raise ValueError("worker_socket_unusable")
        return info.st_gid
    except (OSError, subprocess.SubprocessError):
        raise ValueError("worker_socket_unusable") from None


def launch_arguments(values: dict[str, str], image: str, install_id: str) -> tuple[str, ...]:
    allowed = {"YUCREW_" + name for name in _FILES | _TOOLS | _VALUES}
    if set(values) - allowed or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", install_id):
        raise ValueError("worker_config_invalid")
    data_value = values.get("YUCREW_DATA_DIR")
    if data_value is None:
        raise ValueError("worker_data_missing")
    data = _path(data_value)
    if not data.is_dir():
        raise ValueError("worker_data_missing")
    owner = data.stat()
    if owner.st_uid == 0:
        raise ValueError("worker_data_root_owned")
    if "YUCREW_DATABASE_URL_FILE" not in values:
        raise ValueError("worker_database_file_required")
    # Dùng cùng quy tắc độ dài nhưng không tạo thư mục bằng UID của trình gọi.
    if len(os.fsencode(data / "tmp")) + 40 >= 100:
        raise ValueError("worker_tmp_path_long")
    args = (
        "docker",
        "run",
        "--pull",
        "never",
        "--detach",
        "--init",
        "--name",
        f"aegisflow-worker-{install_id}",
        "--label",
        f"aegisflow.install={install_id}",
        "--label",
        "aegisflow.role=worker",
        "--network",
        "host",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--stop-timeout",
        "60",
        "--user",
        f"{owner.st_uid}:{owner.st_gid}",
        "--group-add",
        str(socket_group()),
        "--pids-limit",
        "512",
        "--cpus",
        "4",
        "--memory",
        "4g",
        "--memory-swap",
        "4g",
        "--mount",
        f"type=bind,src={data},dst={data}",
        "--mount",
        f"type=bind,src={_SOCKET},dst={_SOCKET}",
        "--env",
        f"TMPDIR={data / 'tmp'}",
        "--env",
        "HOME=/nonexistent",
    )
    for key, value in sorted(values.items()):
        suffix = key.removeprefix("YUCREW_")
        if suffix in {"BROWSER_FONTS", "SKILL_ROOTS"}:
            for entry in value.split(":"):
                folder = _path(entry.partition("=")[2] if suffix == "SKILL_ROOTS" else entry)
                if not folder.is_dir():
                    raise ValueError("worker_mount_missing")
                args += ("--mount", f"type=bind,src={folder},dst={folder},readonly")
        if suffix in _FILES | _TOOLS:
            path = _path(value)
            if not path.exists():
                raise ValueError("worker_mount_missing")
            if suffix in {"CLAUDE_PATH", "CODEX_PATH"} and (
                not path.is_file() or not os.access(path, os.X_OK)
            ):
                raise ValueError("worker_cli_invalid")
            if suffix in _FILES:
                info = path.stat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != owner.st_uid
                ):
                    raise ValueError("worker_secret_permissions")
            args += ("--mount", f"type=bind,src={path},dst={path},readonly")
            tool_host = companion_of(path) if suffix == "CODEX_PATH" else None
            if tool_host is not None:
                args += ("--mount", f"type=bind,src={tool_host},dst={tool_host},readonly")
        if any(c in value for c in "\r\n\x00"):
            raise ValueError("worker_config_invalid")
        args += ("--env", f"{key}={value}")
    return (*args, image)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--image", default="aegisflow-worker:s1")
    parser.add_argument("--inside", action="store_true")
    args = parser.parse_args()
    try:
        if args.inside:
            secret = _path(os.environ["YUCREW_DATABASE_URL_FILE"])
            info = secret.stat()
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()
            ):
                raise ValueError("worker_secret_permissions")
            if info.st_size > 4096:
                raise ValueError("worker_secret_invalid")
            os.environ["YUCREW_DATABASE_URL"] = secret.read_text().strip()
            os.execv(sys.executable, (sys.executable, "-m", "aegisflow.orchestration.worker", "--loop"))
        if args.env_file is None:
            raise ValueError("worker_env_file_required")
        values = read_configuration(args.env_file)
        # Kiểm hết cấu hình trước khi tạo định danh trên đĩa.
        launch_arguments(values, args.image, "preflight")
        from aegisflow.orchestration.worker import _install_id

        install_id = _install_id(Path(values["YUCREW_DATA_DIR"]))
        command = launch_arguments(values, args.image, install_id)
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=30,
            env={"PATH": os.defpath, "DOCKER_HOST": "unix:///var/run/docker.sock"},
        )
        if result.returncode:
            raise ValueError("worker_start_failed")
        print("worker_started")
        return 0
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        code = (
            str(error)
            if isinstance(error, ValueError) and str(error).startswith("worker_")
            else "worker_start_failed"
        )
        print(code, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
