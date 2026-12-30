"""Đo CLI đang cài trên máy cho màn hình trạng thái."""

import os
import subprocess
from pathlib import Path

from aegisflow.runtime.profiles import ProfileRejected, cli_version, inspect_binary


def probe_binary(
    path: Path | None, expected: str | None, *, timeout: float = 10, cli: str = "claude"
) -> dict:
    """Chỉ chạy file khi hash đúng bản đã chứng nhận."""
    result: dict[str, str | bool | None] = dict(path_found=False, sha256=None, version=None, reason=None)
    if path is None:
        result["reason"] = "not_configured"
        return result
    try:
        if not path.exists():
            result["reason"] = "not_found"
            return result
        if cli == "codex":
            from aegisflow.runtime.codex_driver import find_codex_binary

            path = find_codex_binary(path)
        if not path.exists():
            result["reason"] = "not_found"
            return result
        result["path_found"] = True

        # Không thực thi khi chưa có chứng nhận.
        def version(file: str) -> str:
            if expected is None:
                raise ProfileRejected("not_certified")
            completed = subprocess.run(
                [file, "--version"],
                capture_output=True,
                timeout=timeout,
                env={"PATH": os.defpath},
                check=True,
            )
            return cli_version(completed.stdout.decode("utf-8"))

        identity = inspect_binary(path, version, expected_sha256=expected)
        result.update(sha256=identity.sha256, version=identity.version)
    except ProfileRejected as error:
        result["reason"] = error.code
    except FileNotFoundError:
        result["reason"] = "not_found"
    except (OSError, subprocess.SubprocessError, UnicodeError, IndexError):
        result["reason"] = "version_failed"
    except ValueError as error:
        result["reason"] = "version_failed" if str(error) == "version_invalid" else "binary_unsafe"
    return result
