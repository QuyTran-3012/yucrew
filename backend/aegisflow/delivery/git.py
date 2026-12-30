"""Thao tác Git trên clone bare."""

import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path


class GitFailed(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _network_code(output: bytes, error: bytes) -> str:
    """Kết quả push lấy từ dòng `!` của --porcelain; chữ do máy chủ gửi không được quyết định."""
    refused = b"\n".join(line for line in output.splitlines() if line.startswith(b"!"))
    if b"(stale info)" in refused:
        return "remote_moved"
    if b"[remote rejected]" in refused:
        return "push_refused"
    fatal = b"\n".join(line for line in error.splitlines() if line.startswith(b"fatal: "))
    if re.search(rb"Authentication failed|could not read (Username|Password)", fatal):
        return "auth_failed"
    if re.search(rb"repository '.*' not found|does not appear to be a git repository", fatal):
        return "not_found"
    if re.search(
        rb"Could not resolve (?:host|proxy)|Connection (?:reset|refused|timed out)|"
        rb"Operation timed out|Failed to connect|HTTP (?:502|503|504)|"
        rb"error: (?:502|503|504)|Empty reply from server|unexpected disconnect|"
        rb"remote end hung up unexpectedly|network is unreachable|"
        rb"gnutls_handshake\(\) failed|SSL_ERROR_SYSCALL|"
        rb"TLS connect error|unexpected eof while reading",
        error,
        re.IGNORECASE,
    ):
        return "network_failed"
    return "transport_failed"


def _run(
    repo: Path,
    args: tuple[str, ...],
    data: bytes | None,
    index: Path | None,
    timeout: int,
    max_bytes: int,
    extra: dict[str, str] | None = None,
    git: str = "git",
    classify: bool = False,
) -> bytes:
    env = {
        "PATH": os.defpath,
        "LC_ALL": "C",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CEILING_DIRECTORIES": str(repo.resolve().parent),
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index.resolve())
    if extra:
        env.update(extra)
    try:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            result = subprocess.run(
                [
                    git,
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "core.attributesFile=/dev/null",
                    "-c",
                    "core.fsmonitor=false",
                    *args,
                ],
                cwd=repo,
                env=env,
                input=data,
                stdout=output,
                stderr=errors,
                timeout=timeout,
                check=False,
            )
            output.seek(0)
            content = output.read(max_bytes + 1)
            errors.seek(0)
            error = errors.read(64 * 1024) if classify else b""
    except subprocess.TimeoutExpired:
        raise GitFailed("network_failed" if classify else "git_failed") from None
    except OSError:
        raise GitFailed("git_failed") from None
    if result.returncode:
        raise GitFailed(_network_code(content, error) if classify else "git_failed")
    if len(content) > max_bytes:
        raise GitFailed("output_too_large")
    return content


def run_git(
    repo: Path,
    *args: str,
    input: bytes | None = None,
    index: Path | None = None,
    timeout: int = 60,
    max_bytes: int = 16 * 1024 * 1024,
) -> bytes:
    return _run(repo, args, input, index, timeout, max_bytes)


def apply_patch(repo: Path, parent_sha: str, patch: bytes) -> str:
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory) / "index"
        run_git(repo, "read-tree", parent_sha, index=index)
        if patch:
            try:
                run_git(repo, "apply", "--cached", "-p1", "--whitespace=nowarn", input=patch, index=index)
            except GitFailed as exc:
                if exc.code != "git_failed":
                    raise
                raise GitFailed("patch_conflict") from None
        return run_git(repo, "write-tree", index=index).decode("ascii").strip()


def commit_tree(repo: Path, tree: str, parent: str, *, message: str, at: datetime) -> str:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("timezone_required")
    date = str(int(at.astimezone(UTC).timestamp())) + " +0000"
    env = {
        "GIT_AUTHOR_NAME": "AegisFlow",
        "GIT_AUTHOR_EMAIL": "aegisflow@localhost",
        "GIT_COMMITTER_NAME": "AegisFlow",
        "GIT_COMMITTER_EMAIL": "aegisflow@localhost",
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
    }
    return (
        _run(repo, ("commit-tree", tree, "-p", parent), message.encode(), None, 60, 1024, env)
        .decode("ascii")
        .strip()
    )


def keep(repo: Path, ref: str, sha: str) -> None:
    if not re.fullmatch(r"refs/aegisflow/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", ref):
        raise GitFailed("invalid_ref")
    run_git(repo, "update-ref", ref, sha)


def diff_trees(repo: Path, base_sha: str, head_sha: str) -> bytes:
    return run_git(
        repo, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames", base_sha, head_sha, "--"
    )
