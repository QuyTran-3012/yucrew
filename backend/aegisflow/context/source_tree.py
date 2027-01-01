"""Đọc object Git mà không checkout."""

import os
import re
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from aegisflow.contracts.artifacts import RepoPath
from aegisflow.contracts.base import Contract

MAX_BATCH_BYTES = 64 * 1024 * 1024


class SourceRejected(ValueError):
    def __init__(self, code: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code if path is None else f"{code}: {path}")


class TreeEntry(Contract):
    path: RepoPath
    kind: Literal["file", "symlink", "submodule"]
    size: int | None
    blob_id: str


def is_protected(path: str) -> bool:
    for component in path.lower().split("/"):
        if (
            component in {".git", ".env", ".npmrc", ".netrc"}
            or (component.startswith(".env.") and component != ".env.example")
            or component.endswith((".pem", ".key"))
            or component.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credentials"))
        ):
            return True
    return False


class SourceTree:
    def __init__(
        self,
        repo: Path,
        sha: str,
        *,
        object_kind: Literal["commit", "tree"] = "commit",
        deadline: float | None = None,
        stop: Callable[[], bool] | None = None,
    ):
        self.object_kind = object_kind
        self.repo = repo
        self.sha = sha
        self.deadline = deadline
        self.stop = stop
        self.ignored = 0
        self._entries: tuple[TreeEntry, ...] | None = None
        self._index: dict[str, TreeEntry] = {}

    def _git(self, *args: str, input_data: bytes | None = None) -> bytes:
        # Bỏ GIT_DIR và các biến tương tự của tiến trình ngoài; không dò lên repo cha, không tải thêm object.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            {
                "GIT_CEILING_DIRECTORIES": str(self.repo.resolve().parent),
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1",
            }
        )
        try:
            remaining = self.deadline - time.monotonic() if self.deadline is not None else 10.0
            if remaining <= 0:
                raise SourceRejected("git_failed")
            command = ["git", "-c", "core.hooksPath=/dev/null", *args]
            if self.stop is None:
                result = subprocess.run(
                    command,
                    cwd=self.repo,
                    env=env,
                    input=input_data,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=min(10.0, remaining),
                    check=False,
                )
            else:
                end = time.monotonic() + min(10.0, remaining)
                with subprocess.Popen(
                    command,
                    cwd=self.repo,
                    env=env,
                    stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                ) as process:
                    pending = input_data
                    while True:
                        left = end - time.monotonic()
                        if left <= 0 or self.stop():
                            process.kill()
                            process.communicate()
                            raise SourceRejected("git_failed")
                        try:
                            output, _ = process.communicate(input=pending, timeout=min(0.1, left))
                            result = subprocess.CompletedProcess(command, process.returncode, output)
                            break
                        except subprocess.TimeoutExpired:
                            pending = None
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceRejected("git_failed") from exc
        if result.returncode:
            raise SourceRejected("revision_missing")
        return result.stdout

    def paths(self) -> tuple[TreeEntry, ...]:
        if self._entries is not None:
            return self._entries
        if not re.fullmatch(r"[0-9a-f]{40}", self.sha):
            raise SourceRejected("revision_missing")
        output = self._git(
            "ls-tree", "-r", "-l", "-z", "--full-tree", self.sha + "^{" + self.object_kind + "}"
        )
        records = output.split(b"\0")[:-1]
        if len(records) > 50000:
            raise SourceRejected("tree_too_large")
        entries = []
        adapter = TypeAdapter(RepoPath)
        for record in records:
            metadata, name = record.split(b"\t", 1)
            mode, _, oid, size = metadata.split()
            try:
                path = adapter.validate_python(name.decode("utf-8"))
            except (UnicodeDecodeError, ValidationError):
                self.ignored += 1
                continue
            kind = "symlink" if mode == b"120000" else "submodule" if mode == b"160000" else "file"
            entries.append(
                TreeEntry(
                    path=path,
                    kind=kind,
                    size=None if size == b"-" else int(size),
                    blob_id=oid.decode("ascii"),
                )
            )
        self._entries = tuple(entries)
        self._index = {entry.path: entry for entry in entries}
        return self._entries

    def read(self, path: str, max_bytes: int = 1024 * 1024) -> bytes:
        if is_protected(path):
            raise SourceRejected("protected")
        self.paths()
        entry = self._index.get(path)
        if entry is None:
            raise SourceRejected("path_missing")
        if entry.kind != "file":
            raise SourceRejected(entry.kind)
        if entry.size is None or entry.size > max_bytes:
            raise SourceRejected("too_large")
        data = self._git("cat-file", "blob", entry.blob_id)
        if b"\0" in data[:8192]:
            raise SourceRejected("binary")
        return data

    def read_many(
        self, paths: tuple[str, ...], max_bytes: int = 1024 * 1024
    ) -> tuple[Mapping[str, bytes], Mapping[str, str]]:
        self.paths()
        accepted: list[tuple[str, TreeEntry]] = []
        refused: dict[str, str] = {}
        total = 0
        exhausted = False
        for path in dict.fromkeys(paths):
            entry = self._index.get(path)
            if is_protected(path):
                refused[path] = "protected"
            elif entry is None:
                refused[path] = "path_missing"
            elif entry.kind != "file":
                refused[path] = entry.kind
            elif entry.size is None or entry.size > max_bytes:
                refused[path] = "too_large"
            elif exhausted or total + entry.size > MAX_BATCH_BYTES:
                exhausted = True
                refused[path] = "too_large"
            else:
                accepted.append((path, entry))
                total += entry.size
        if not accepted:
            return {}, refused
        output = self._git(
            "cat-file",
            "--batch",
            input_data=b"".join(entry.blob_id.encode("ascii") + b"\n" for _, entry in accepted),
        )
        data: dict[str, bytes] = {}
        offset = 0
        for path, entry in accepted:
            end = output.find(b"\n", offset)
            if end < 0 or entry.size is None:
                raise SourceRejected("git_failed")
            header = output[offset:end].split()
            if header != [entry.blob_id.encode("ascii"), b"blob", str(entry.size).encode("ascii")]:
                raise SourceRejected("git_failed")
            start = end + 1
            end = start + entry.size
            if end >= len(output) or output[end : end + 1] != b"\n":
                raise SourceRejected("git_failed")
            blob = output[start:end]
            if b"\0" in blob[:8192]:
                refused[path] = "binary"
            else:
                data[path] = blob
            offset = end + 1
        return data, refused
