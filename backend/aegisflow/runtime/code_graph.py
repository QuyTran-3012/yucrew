"""Ranh giới dữ liệu và hộp chạy cho bản đồ mã theo commit."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from pathlib import Path, PurePosixPath
from threading import Event, Thread
from typing import TYPE_CHECKING, Concatenate, Literal

if TYPE_CHECKING:
    from aegisflow.quality.impact import SyntaxNode

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceRejected, SourceTree, is_protected
from aegisflow.contracts.base import Contract

# Lượt thử 0.9.138 đạt đỉnh 2.330.124.288 byte và 119,547 giây.
MEMORY_BYTES = 3 * 1024**3
CPUS = 4
PIDS = 128
TIMEOUT_SECONDS = 570
QUERY_TIMEOUT_SECONDS = 30
OUTPUT_BYTES = 256 * 1024**2
QUERY_BYTES = 64 * 1024
TOOL_VERSION = "0.9.138"
QueryKind = Literal["callers", "tests", "def", "outline", "importers", "god-nodes", "cycles"]
QueryState = Literal["found", "none_found", "ambiguous", "no_match", "failed"]
_KINDS = frozenset(("callers", "tests", "def", "outline", "importers", "god-nodes", "cycles"))
_NAME = re.compile(r"[A-Za-z0-9_$][A-Za-z0-9_$./:-]{0,199}\Z")
_LINE = re.compile(r"(.+?):([1-9][0-9]{0,9})(?:\s+(.+))?")
_SYMBOL = re.compile(r"(?:async\s+def|def|class)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(")


class GraphError(Exception):
    def __init__(self, code: str, *, output: bytes | None = None):
        self.code = code
        self.output = output
        super().__init__(code)


class QueryItem(Contract):
    path: str | None = None
    line: int | None = None
    name: str | None = None
    paths: tuple[str, ...] = ()
    count: int | None = None


class QueryResult(Contract):
    state: QueryState
    code: str | None = None
    items: tuple[QueryItem, ...] = ()
    truncated: bool = False
    incomplete: bool = False


class OmittedFiles(Contract):
    secret: int = 0
    generated: int = 0
    too_large: int = 0
    link: int = 0
    unreadable: int = 0


_NO_OMISSIONS = OmittedFiles()


class SnapshotStats(Contract):
    code_files: int
    omitted: OmittedFiles


def _path(value: str) -> str | None:
    path = PurePosixPath(value)
    if (
        len(value) > 512
        or path.is_absolute()
        or not value
        or any(part in (".", "..") for part in value.split("/"))
        or any(unicodedata.category(char).startswith("C") for char in value)
    ):
        return None
    return value


def container_args(install: str, image: str, source: Path, kind: str, name: str | None) -> tuple[str, ...]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", install):
        raise GraphError("invalid_install")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise GraphError("image_unavailable")
    if kind not in _KINDS | {"update"}:
        raise GraphError("invalid_query")
    if kind not in ("update", "god-nodes", "cycles"):
        if (
            name is None
            or name.startswith("-")
            or _path(name) is None
            or (kind not in ("outline", "importers") and _NAME.fullmatch(name) is None)
        ):
            raise GraphError("invalid_name")
    elif name is not None:
        raise GraphError("invalid_name")
    if not source.is_absolute() or "," in str(source):
        raise GraphError("invalid_path")
    args = (
        "--read-only",
        "--user",
        "10001:10001",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--cpus",
        str(CPUS),
        "--memory",
        str(MEMORY_BYTES),
        "--memory-swap",
        str(MEMORY_BYTES),
        "--pids-limit",
        str(PIDS),
        "--ulimit",
        f"fsize={OUTPUT_BYTES}:{OUTPUT_BYTES}",
        "--ulimit",
        "core=0:0",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=134217728",
        "--mount",
        f"type=bind,src={source},dst=/source,readonly",
        "--tmpfs",
        f"/output:rw,nosuid,nodev,noexec,size={OUTPUT_BYTES},uid=10001,gid=10001",
        "--label",
        f"aegisflow.install={install}",
        "-e",
        "GRAPHIFY_OUT=/output/graphify-out",
        "-e",
        "GRAPHIFY_BACKEND=none",
        "-e",
        "GRAPHIFY_QUERY_LOG_DISABLE=1",
        "-e",
        "PYTHONHASHSEED=0",
        "--workdir",
        "/source",
        image,
        kind,
    )
    if kind == "update":
        return (*args, "/source")
    if kind in ("god-nodes", "cycles"):
        return (*args, "--json", "--graph", "/output/graphify-out/graph.json")
    return (*args, name or "", "--graph", "/output/graphify-out/graph.json")


def parse_query(kind: str, exit_code: int, raw: bytes, *, truncated: bool = False) -> QueryResult:
    if kind not in _KINDS or exit_code not in (0, 3, 4) or len(raw) > QUERY_BYTES:
        return QueryResult(
            state="failed", code="query_output_invalid", truncated=truncated or len(raw) > QUERY_BYTES
        )
    if exit_code == 3:
        return QueryResult(state="ambiguous", truncated=truncated)
    if exit_code == 4:
        return QueryResult(state="no_match", truncated=truncated)
    raw = mask_secrets(raw)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return QueryResult(
            state="failed", code="query_output_invalid", truncated=truncated or len(raw) > QUERY_BYTES
        )
    if any(unicodedata.category(c).startswith("C") and c not in "\n\t\r" for c in text):
        return QueryResult(
            state="failed", code="query_output_invalid", truncated=truncated or len(raw) > QUERY_BYTES
        )
    if kind in ("god-nodes", "cycles"):
        try:
            data = json.loads(text)
            if not isinstance(data, list):
                raise ValueError
            items = []
            for item in data:
                if not isinstance(item, dict):
                    raise ValueError
                if kind == "cycles":
                    paths = item.get("cycle")
                    if (
                        not isinstance(paths, list)
                        or not paths
                        or any(not isinstance(p, str) or _path(p) is None for p in paths)
                    ):
                        raise ValueError
                    items.append(QueryItem(paths=tuple(paths)))
                else:
                    label = item.get("label")
                    degree = item.get("degree")
                    if (
                        not isinstance(label, str)
                        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\(\))?", label)
                        or not isinstance(degree, int)
                        or degree < 0
                    ):
                        raise ValueError
                    items.append(QueryItem(name=label.removesuffix("()"), count=degree))
            return QueryResult(
                state="found" if items else "none_found", items=tuple(items), truncated=truncated
            )
        except (ValueError, TypeError, RecursionError):
            return QueryResult(
                state="failed", code="query_output_invalid", truncated=truncated or len(raw) > QUERY_BYTES
            )
    items = []
    for line in text.splitlines():
        if line == "rg agrees" or re.fullmatch(
            r"no (?:tests found exercising|importers recorded for) .+", line
        ):
            continue
        match = _LINE.fullmatch(line)
        if not match or _path(match.group(1)) is None:
            return QueryResult(
                state="failed", code="query_output_invalid", truncated=truncated or len(raw) > QUERY_BYTES
            )
        symbol = _SYMBOL.match(match.group(3) or "")
        items.append(
            QueryItem(path=match.group(1), line=int(match.group(2)), name=symbol.group(1) if symbol else None)
        )
    if not items:
        return QueryResult(state="none_found" if text.strip() else "failed", truncated=truncated)
    if kind == "def" and len(items) > 1 or kind == "outline" and len({item.path for item in items}) > 1:
        return QueryResult(state="ambiguous", items=tuple(items), truncated=truncated)
    return QueryResult(state="found", items=tuple(items), truncated=truncated)


# Một file gồm metadata và graph cho phép công bố cả hai bằng một liên kết nguyên tử.
class GraphMetadata(Contract):
    repository: str
    commit: str
    sha256: str
    tool_version: str
    image_digest: str
    code_files: int
    inferred_links: int
    duration_seconds: float
    size_bytes: int
    omitted: OmittedFiles | None = None


def _graph(raw: bytes) -> tuple[dict, int]:
    if len(raw) > OUTPUT_BYTES:
        raise GraphError("graph_too_large")
    try:
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("nodes"), list)
            or not isinstance(data.get("links"), list)
        ):
            raise ValueError
        if any(not isinstance(item, dict) for item in data["nodes"] + data["links"]):
            raise ValueError
        return data, sum(item.get("confidence") == "INFERRED" for item in data["links"])
    except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
        raise GraphError("graph_invalid") from None


@contextmanager
def graph_access(data_dir: Path, *, exclusive: bool = False, wait: bool = True) -> Iterator[None]:
    runtime = data_dir / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    fd = os.open(runtime / "graph-files.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, flags | (0 if wait else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def _graph_reader[**P, R](
    fn: Callable[Concatenate[Path, Path, P], R],
) -> Callable[Concatenate[Path, Path, P], R]:
    @wraps(fn)
    def wrapped(repo: Path, data_dir: Path, *args: P.args, **kwargs: P.kwargs) -> R:
        with graph_access(data_dir):
            return fn(repo, data_dir, *args, **kwargs)

    return wrapped


class GraphStore:
    def __init__(self, root: Path):
        self.root = root / "code-graphs"

    def path(self, repository: str, commit: str) -> Path:
        if not repository or len(repository) > 512 or not re.fullmatch(r"[a-f0-9]{40}", commit):
            raise GraphError("invalid_identity")
        try:
            key = hashlib.sha256(repository.encode()).hexdigest()
        except UnicodeEncodeError:
            raise GraphError("invalid_identity") from None
        return self.root / key / (commit + ".graph")

    def check_header(self, repository: str, commit: str, sha256: str | None, size: int | None) -> bool:
        path = self.path(repository, commit)
        try:
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
            with os.fdopen(fd, "rb", buffering=0) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError
                header = stream.readline(8193)
                if len(header) > 8192 or not header.endswith(b"\n"):
                    raise ValueError
                metadata = GraphMetadata.model_validate_json(header)
                if (
                    metadata.repository != repository
                    or metadata.commit != commit
                    or metadata.sha256 != sha256
                    or metadata.size_bytes != size
                    or info.st_size != len(header) + metadata.size_bytes
                ):
                    raise ValueError
            return True
        except FileNotFoundError:
            return False
        except (OSError, ValueError, GraphError):
            raise GraphError("graph_corrupt") from None

    def read(self, repository: str, commit: str) -> tuple[GraphMetadata, bytes] | None:
        try:
            with graph_access(self.root.parent):
                return self._read(repository, commit)
        except OSError:
            raise GraphError("store_failed") from None

    def _read(self, repository: str, commit: str) -> tuple[GraphMetadata, bytes] | None:
        path = self.path(repository, commit)
        try:
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise ValueError
            with os.fdopen(fd, "rb") as stream:
                header = stream.readline(8193)
                if len(header) > 8192 or not header.endswith(b"\n"):
                    raise ValueError
                metadata = GraphMetadata.model_validate_json(header)
                raw = stream.read(OUTPUT_BYTES + 1)
            if (
                metadata.repository != repository
                or metadata.commit != commit
                or metadata.size_bytes != len(raw)
                or metadata.sha256 != hashlib.sha256(raw).hexdigest()
            ):
                raise ValueError
            _, inferred = _graph(raw)
            if inferred != metadata.inferred_links:
                raise ValueError
            return metadata, raw
        except FileNotFoundError:
            return None
        except (OSError, ValueError, GraphError):
            raise GraphError("graph_corrupt") from None

    def latest(self, repository: str, exclude: str) -> tuple[GraphMetadata, bytes] | None:
        directory = self.path(repository, exclude).parent
        try:
            candidates = [
                p
                for p in directory.glob("*.graph")
                if re.fullmatch(r"[a-f0-9]{40}\.graph", p.name) and p.stem != exclude
            ]
            if not candidates:
                return None
            newest = max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name))
            return self.read(repository, newest.stem)
        except OSError:
            raise GraphError("store_failed") from None

    def publish(
        self,
        repository: str,
        commit: str,
        raw: bytes,
        *,
        image: str,
        files: int,
        duration: float,
        omitted: OmittedFiles | None = _NO_OMISSIONS,
    ) -> GraphMetadata:
        path = self.path(repository, commit)
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or files < 0 or duration < 0:
            raise GraphError("invalid_metadata")
        _, inferred = _graph(raw)
        metadata = GraphMetadata(
            repository=repository,
            commit=commit,
            sha256=hashlib.sha256(raw).hexdigest(),
            tool_version=TOOL_VERSION,
            image_digest=image,
            code_files=files,
            inferred_links=inferred,
            duration_seconds=duration,
            size_bytes=len(raw),
            omitted=omitted,
        )
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(prefix=".graph-", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "wb") as stream:
                stream.write(metadata.model_dump_json().encode() + b"\n")
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            with open(temporary, "rb") as stream:
                stream.readline()
                if hashlib.sha256(stream.read()).hexdigest() != metadata.sha256:
                    raise GraphError("graph_corrupt")
            try:
                os.link(temporary, path)
            except FileExistsError:
                try:
                    current = self.read(repository, commit)
                except GraphError as error:
                    if error.code != "graph_corrupt":
                        raise
                    current = None
                if (
                    current is None
                    or current[0].image_digest != image
                    or current[0].tool_version != TOOL_VERSION
                    or current[0].omitted is None
                ):
                    os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            result = self.read(repository, commit)
            if result is None:
                raise GraphError("store_failed")
            return result[0]
        except OSError:
            raise GraphError("store_failed") from None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)


_SKIP = frozenset(
    (
        ".git",
        "node_modules",
        "vendor",
        "vendors",
        "vendored",
        "third_party",
        "third-party",
        "dist",
        "build",
        ".next",
        "coverage",
        "__pycache__",
        "graphify-out",
        "generated",
        "gen",
        "target",
        ".venv",
        "venv",
        ".cache",
    )
)
_CODE_EXTENSIONS = frozenset(
    (
        ".f",
        ".f03",
        ".f08",
        ".f90",
        ".f95",
        ".asd",
        ".astro",
        ".bash",
        ".blood",
        ".c",
        ".cbl",
        ".cc",
        ".cjs",
        ".cl",
        ".cls",
        ".cob",
        ".cobol",
        ".cpp",
        ".cpy",
        ".cs",
        ".cshtml",
        ".csproj",
        ".css",
        ".cts",
        ".cu",
        ".cuh",
        ".cxx",
        ".dart",
        ".dfm",
        ".dm",
        ".dme",
        ".dmf",
        ".dmi",
        ".dmm",
        ".dpk",
        ".dpr",
        ".ejs",
        ".erl",
        ".escript",
        ".ets",
        ".ex",
        ".exs",
        ".fsproj",
        ".go",
        ".gradle",
        ".groovy",
        ".h",
        ".hcl",
        ".hpp",
        ".hrl",
        ".inc",
        ".ino",
        ".java",
        ".jl",
        ".js",
        ".jsx",
        ".kt",
        ".kts",
        ".lfm",
        ".liquid",
        ".lisp",
        ".lpk",
        ".lpr",
        ".lsp",
        ".lua",
        ".luau",
        ".m",
        ".metal",
        ".mjs",
        ".ml",
        ".mli",
        ".mm",
        ".mts",
        ".pas",
        ".php",
        ".pp",
        ".ps1",
        ".psd1",
        ".psm1",
        ".py",
        ".r",
        ".rake",
        ".razor",
        ".rb",
        ".resource",
        ".robot",
        ".rs",
        ".scala",
        ".sh",
        ".sln",
        ".slnx",
        ".sol",
        ".sql",
        ".sv",
        ".svelte",
        ".svh",
        ".swift",
        ".tf",
        ".tfvars",
        ".toc",
        ".trigger",
        ".ts",
        ".tsx",
        ".v",
        ".vb",
        ".vbproj",
        ".vh",
        ".vue",
        ".xaml",
        ".zig",
    )
)

FILE_BYTES = 2 * 1024**2


def _indexable(path: str) -> bool:
    lower = path.lower()
    return (
        not (_SKIP & set(lower.split("/")))
        and ".min." not in lower
        and ".generated." not in lower
        and not lower.endswith(("_pb2.py", "_pb2_grpc.py"))
        and PurePosixPath(lower).suffix in _CODE_EXTENSIONS
    )


def _commit_absent(repo: Path, commit: str) -> bool:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CEILING_DIRECTORIES=str(repo.resolve().parent),
        GIT_NO_LAZY_FETCH="1",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    try:
        probe = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "cat-file", "--batch-check"],
            cwd=repo,
            env=env,
            input=(commit + "^{commit}\n").encode(),
            capture_output=True,
            timeout=10,
            check=False,
        )
        if probe.returncode or probe.stderr or probe.stdout != (commit + "^{commit} missing\n").encode():
            return False
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "cat-file", "-e", commit + "^{commit}"],
            cwd=repo,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        return result.returncode == 128
    except (OSError, subprocess.TimeoutExpired):
        return False


def export_snapshot(
    repo: Path,
    commit: str,
    destination: Path,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
) -> SnapshotStats:
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise GraphError("invalid_commit")
    try:
        tree = (
            SourceTree(repo, commit, deadline=deadline, stop=stop)
            if deadline is not None
            else SourceTree(repo, commit)
        )
        entries = tree.paths()
        counts = dict(secret=0, generated=0, too_large=0, link=0, unreadable=getattr(tree, "ignored", 0))
        candidates = []
        for entry in entries:
            if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
                raise GraphError("query_timeout")
            path = entry.path
            if entry.kind == "symlink":
                counts["link"] += 1
            elif entry.kind != "file":
                continue
            elif is_protected(path) or find_secrets(path.encode()):
                counts["secret"] += 1
            elif not _indexable(path):
                if (
                    _SKIP & set(path.lower().split("/"))
                    or ".min." in path.lower()
                    or ".generated." in path.lower()
                    or path.lower().endswith(("_pb2.py", "_pb2_grpc.py"))
                ):
                    counts["generated"] += 1
            elif entry.size is None:
                counts["unreadable"] += 1
            elif entry.size > FILE_BYTES:
                counts["too_large"] += 1
            else:
                candidates.append(path)
        destination.mkdir(parents=True, exist_ok=True)
        count = 0
        for offset in range(0, len(candidates), 16):
            if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
                raise GraphError("query_timeout")
            batch = tuple(candidates[offset : offset + 16])
            try:
                blobs, refused = tree.read_many(batch, FILE_BYTES)
            except SourceRejected:
                if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
                    raise GraphError("query_timeout") from None
                recovered: dict[str, bytes] = {}
                failures: dict[str, str] = {}
                for path in batch:
                    if (stop is not None and stop()) or (
                        deadline is not None and time.monotonic() >= deadline
                    ):
                        raise GraphError("query_timeout") from None
                    try:
                        part, rejected = tree.read_many((path,), FILE_BYTES)
                        recovered.update(part)
                        failures.update(rejected)
                    except SourceRejected:
                        failures[path] = "unreadable"
                blobs, refused = recovered, failures
            counts["unreadable"] += len(refused)
            for path, data in blobs.items():
                if (stop is not None and stop()) or (deadline is not None and time.monotonic() >= deadline):
                    raise GraphError("query_timeout")
                header = data[:2048].lower()
                if find_secrets(data):
                    counts["secret"] += 1
                    continue
                if b"@generated" in header or (b"code generated" in header and b"do not edit" in header):
                    counts["generated"] += 1
                    continue
                target = destination / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                count += 1
        return SnapshotStats(code_files=count, omitted=OmittedFiles(**counts))
    except SourceRejected as exc:
        if exc.code == "revision_missing" and _commit_absent(repo, commit):
            raise GraphError("commit_missing") from None
        raise GraphError(exc.code) from None
    except OSError:
        raise GraphError("snapshot_failed") from None


_WRAPPER = r"""import os, pathlib, subprocess, sys
root = pathlib.Path('/output/graphify-out')
root.mkdir(parents=True, exist_ok=True)
cache = sys.stdin.buffer.read(268435457)
if len(cache) > 268435456:
    sys.exit(1)
if cache:
    (root / 'graph.json').write_bytes(cache)
kind = sys.argv[1]
with open('/output/tool-output', 'wb') as output:
    result = subprocess.run(['graphify', *sys.argv[1:]], stdout=output,
                            stderr=subprocess.DEVNULL, check=False)
if result.returncode:
    sys.exit(result.returncode)
path = root / 'graph.json' if kind == 'update' else pathlib.Path('/output/tool-output')
limit = 268435456 if kind == 'update' else 65536
with path.open('rb') as source:
    sys.stdout.buffer.write(source.read(limit + 1))
"""


# Chỉ cache loader đã kiểm trong image ghim; khác mã thì dùng CLI nguyên bản.
_FORK_DRIVER = r"""import gc, hashlib, importlib.metadata, inspect

def prepare_queries(graph_path, questions):
    try:
        if importlib.metadata.version('graphifyy') != '0.9.138':
            return None
        import graphify.terse as terse
        import graphify.affected as affected
        import graphify.cli as cli
        import graphify.paths as paths
        import graphify.__main__ as entry
        expected = (
            (terse.load_graph, '5ce27a213d60383f40d7d87b9eff761671b2f9e06b0709c4181db92ce539a2f2'),
            (affected.load_graph, '9761dbfd3aae0d364800ee4ae68a8e791220ac4a4a8becce93a98e4c2fa7fef5'),
            (cli._load_cli_graph, 'cfcdff96ff38eb8c39f4b15ac6ed3e591ec7e6b6bfb4c7282719d15b95bf630f'),
            (paths.read_graph_json, 'a474f2c09d8c03590bc20038c4aa5cdce7ef4343202a339159e83c3778851355'),
        )
        if any(hashlib.sha256(inspect.getsource(fn).encode()).hexdigest() != digest
               for fn, digest in expected):
            return None
        kinds = {kind for kind, _ in questions}
        if kinds & cli._TERSE_COMMANDS:
            import graphify.sections
        if kinds & {'god-nodes', 'cycles'}:
            import graphify.analyze
        gp = graph_path.resolve()
        reader = paths.read_graph_json
        raw = reader(gp)
        def read_once(path):
            if pathlib.Path(path).resolve() != gp:
                return reader(path)
            return dict(raw, nodes=list(raw['nodes']), links=list(raw.get('links', raw.get('edges', []))))
        paths.read_graph_json = read_once
        try:
            terse_graph = terse.load_graph(str(gp)) if kinds & cli._TERSE_COMMANDS else None
            directed = cli._load_cli_graph(gp) if kinds & {'affected', 'god-nodes', 'cycles'} else None
        finally:
            paths.read_graph_json = reader
        def memoized(loader, graph):
            def load(path):
                return graph if pathlib.Path(path).resolve() == gp else loader(path)
            return load
        if terse_graph is not None:
            if isinstance(terse_graph, tuple):
                return None
            terse.load_graph = memoized(terse.load_graph, terse_graph)
        if directed is not None:
            affected.load_graph = memoized(affected.load_graph, directed)
            cli._load_cli_graph = memoized(cli._load_cli_graph, directed)
        gc.collect()
        gc.freeze()
        return entry.main
    except Exception:
        return None

class ForkedQuery:
    def __init__(self, args, output, main):
        sys.stdout.flush()
        sys.stderr.flush()
        self.returncode = None
        self.pid = os.fork()
        if self.pid == 0:
            status = 1
            try:
                os.setsid()
                os.dup2(output.fileno(), 1)
                with open(os.devnull, 'r+b') as null:
                    os.dup2(null.fileno(), 0)
                    os.dup2(null.fileno(), 2)
                sys.argv = args
                try:
                    main()
                    status = 0
                except SystemExit as exc:
                    status = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
                sys.stdout.flush()
            except BaseException:
                status = 1
            os._exit(status)
    def poll(self):
        if self.returncode is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode
    def wait(self):
        if self.returncode is None:
            _, status = os.waitpid(self.pid, 0)
            self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode
"""


_BATCH_WRAPPER = (
    _FORK_DRIVER
    + r"""import base64, json, os, pathlib, signal, subprocess, sys, time
settings = json.loads(sys.stdin.buffer.readline(65537))
root = pathlib.Path('/output/graphify-out')
root.mkdir(parents=True, exist_ok=True)
cache = sys.stdin.buffer.read(268435457)
if len(cache) > 268435456:
    sys.exit(1)
(root / 'graph.json').write_bytes(cache)
end = time.monotonic() + settings['deadline']
del cache
main = prepare_queries(root / 'graph.json', settings['questions'])
for index, (kind, name) in enumerate(settings['questions']):
    remaining = end - time.monotonic()
    if remaining <= 0:
        break
    args = ['graphify', kind]
    if name is not None:
        args.append(name)
    if kind in ('cycles', 'god-nodes'):
        args.append('--json')
    args.extend(['--graph', str(root / 'graph.json')])
    code = None
    clipped = False
    with open('/output/tool-output', 'w+b') as output:
        process = (ForkedQuery(args, output, main) if main is not None else
                   subprocess.Popen(args, stdout=output, stderr=subprocess.DEVNULL, start_new_session=True))
        question_end = time.monotonic() + min(remaining, settings['timeout'])
        while process.poll() is None:
            if os.fstat(output.fileno()).st_size > settings['limit']:
                clipped = True
                break
            if time.monotonic() >= question_end:
                code = 'query_timeout'
                break
            time.sleep(0.005)
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                try:
                    os.kill(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        process.wait()
        output.seek(0)
        raw = output.read(settings['limit'] + 1)
        clipped = clipped or len(raw) > settings['limit']
    print(json.dumps([index, process.returncode, base64.b64encode(raw).decode(), clipped, code]), flush=True)
"""
)


def _check_image(image: str, deadline: float | None = None, stop: Callable[[], bool] | None = None) -> None:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise GraphError("image_unavailable")
    try:
        command = ["docker", "image", "inspect", "--format", "{{.Id}}", image]
        timeout = min(30.0, max(0.001, deadline - time.monotonic())) if deadline is not None else 30.0
        if stop is None:
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False
            )
        else:
            end = time.monotonic() + timeout
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                while True:
                    left = end - time.monotonic()
                    if left <= 0 or stop():
                        process.kill()
                        process.communicate()
                        raise GraphError("image_unavailable")
                    try:
                        output, _ = process.communicate(timeout=min(0.1, left))
                        result = subprocess.CompletedProcess(command, process.returncode, output)
                        break
                    except subprocess.TimeoutExpired:
                        pass
        if result.returncode or result.stdout.decode("ascii").strip() != image:
            raise GraphError("image_unavailable")
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        raise GraphError("image_unavailable") from None


def _run_box(
    install: str,
    image: str,
    source: Path,
    kind: str,
    name: str | None,
    *,
    graph: bytes | None = None,
    questions: Sequence[tuple[QueryKind, str | None]] | None = None,
    deadline: float | None = None,
    stop: Callable[[], bool] | None = None,
    parser_script: str | None = None,
) -> tuple[int, bytes, bool]:
    args = container_args(install, image, source, kind, name)
    image_index = args.index(image)
    options = list(args[:image_index])
    if parser_script is not None:
        mount = options.index("--mount")
        del options[mount : mount + 2]
        options[options.index("--workdir") + 1] = "/tmp"
    if kind == "update":
        options.extend(("--label", "aegisflow.graph=build"))
    name_id = "aegisflow-graph-" + uuid.uuid4().hex
    call_id = uuid.uuid4().hex
    command = (
        "docker",
        "create",
        "--interactive",
        "--pull",
        "never",
        "--name",
        name_id,
        "--label",
        f"aegisflow.call={call_id}",
        *options,
        "--entrypoint",
        "python",
        image,
        "-c",
        parser_script if parser_script is not None else (_WRAPPER if questions is None else _BATCH_WRAPPER),
        *args[image_index + 1 :],
    )
    created = False
    uncertain = False
    finished = Event()
    cancelled = Event()
    removed = Event()
    monitor = None

    def cleanup_timeout() -> float:
        # Hết hạn câu hỏi vẫn phải đủ thời gian xóa hộp, nếu không hộp bị bỏ lại.
        return min(30.0, max(5.0, deadline - time.monotonic())) if deadline is not None else 30.0

    try:
        if stop is not None and stop():
            raise GraphError("build_stopped")
        creation = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=min(30, max(0.001, deadline - time.monotonic())) if deadline else 30,
            check=False,
        )
        if creation.returncode:
            raise GraphError("box_unavailable")
        created = True
        if stop is not None:

            def watch() -> None:
                while not finished.wait(0.1):
                    if stop():
                        cancelled.set()
                        try:
                            cleanup = subprocess.run(
                                ["docker", "rm", "-f", name_id],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=cleanup_timeout(),
                                check=False,
                            )
                            if cleanup.returncode == 0:
                                removed.set()
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                        return

            monitor = Thread(target=watch, daemon=True)
            monitor.start()
        payload = graph or b""
        if questions is not None:
            payload = (
                json.dumps(
                    {
                        "questions": questions,
                        "deadline": max(0, deadline - time.monotonic()) if deadline else 20,
                        "timeout": QUERY_TIMEOUT_SECONDS,
                        "limit": QUERY_BYTES,
                    }
                ).encode()
                + b"\n"
                + payload
            )
        result = subprocess.run(
            ("docker", "start", "--attach", "--interactive", name_id),
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=max(0.001, deadline - time.monotonic())
            if deadline
            else (TIMEOUT_SECONDS if kind == "update" else QUERY_TIMEOUT_SECONDS),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        uncertain = True
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                listed = subprocess.run(
                    (
                        "docker",
                        "ps",
                        "-aq",
                        "--no-trunc",
                        "--filter",
                        f"label=aegisflow.install={install}",
                        "--filter",
                        f"label=aegisflow.call={call_id}",
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                    check=False,
                )
                for identifier in listed.stdout.decode("ascii").split():
                    subprocess.run(
                        ("docker", "rm", "-f", identifier),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=0.5,
                        check=False,
                    )
            except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
                pass
            time.sleep(0.1)
        if questions is None:
            raise GraphError("graph_timeout" if kind == "update" else "query_timeout") from None
        result = subprocess.CompletedProcess((), -1, stdout=exc.output or b"")
    except OSError:
        raise GraphError("image_unavailable") from None
    finally:
        finished.set()
        if monitor is not None:
            monitor.join()
        if created or uncertain:
            try:
                cleanup = subprocess.run(
                    ["docker", "rm", "-f", name_id],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=cleanup_timeout(),
                    check=False,
                )
                if cleanup.returncode and not removed.is_set():
                    raise GraphError("cleanup_failed")
            except (OSError, subprocess.TimeoutExpired):
                raise GraphError("cleanup_failed") from None
    if cancelled.is_set():
        raise GraphError("build_stopped", output=result.stdout if questions is not None else None)
    limit = (
        64 * 1024 * 1024
        if parser_script is not None
        else OUTPUT_BYTES
        if kind == "update"
        else (64 * (QUERY_BYTES * 2 + 1024) if questions is not None else QUERY_BYTES)
    )
    return result.returncode, result.stdout[:limit], len(result.stdout) > limit


@_graph_reader
def build(
    repo: Path,
    data_dir: Path,
    repository: str,
    commit: str,
    *,
    install: str,
    image: str,
    previous_commit: str | None = None,
    stop: Callable[[], bool] | None = None,
    force: bool = False,
) -> GraphMetadata:
    _check_image(image)
    store = GraphStore(data_dir)
    try:
        existing = store.read(repository, commit)
    except GraphError as error:
        if error.code != "graph_corrupt":
            raise
        existing = None
    if (
        not force
        and existing is not None
        and existing[0].image_digest == image
        and existing[0].tool_version == TOOL_VERSION
        and existing[0].omitted is not None
    ):
        return existing[0]
    try:
        cached = (
            store.read(repository, previous_commit)
            if previous_commit is not None
            else store.latest(repository, commit)
        )
    except GraphError as error:
        if error.code not in ("graph_corrupt", "store_failed"):
            raise
        cached = None
    if cached is not None and (
        cached[0].image_digest != image or cached[0].tool_version != TOOL_VERSION or cached[0].omitted is None
    ):
        cached = None
    start = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="graph-", dir=data_dir) as temp:
            root = Path(temp)
            root.chmod(0o755)
            source = root / "source"
            snapshot = export_snapshot(repo, commit, source)
            if stop is not None and stop():
                raise GraphError("build_stopped")
            result, raw, clipped = _run_box(
                install, image, source, "update", None, graph=None if cached is None else cached[1], stop=stop
            )
            if result or clipped:
                raise GraphError("build_failed")
            return store.publish(
                repository,
                commit,
                raw,
                image=image,
                files=snapshot.code_files,
                omitted=snapshot.omitted,
                duration=time.monotonic() - start,
            )
    except OSError:
        raise GraphError("build_failed") from None


def query(
    repo: Path,
    data_dir: Path,
    repository: str,
    commit: str,
    kind: QueryKind,
    name: str | None = None,
    *,
    install: str,
) -> QueryResult:
    return query_many(repo, data_dir, repository, commit, ((kind, name),), install=install)[0]


def _query_result(
    kind: QueryKind, name: str | None, code: int, raw: bytes, clipped: bool, paths: set[str], incomplete: bool
) -> QueryResult:
    if clipped:
        if kind in ("cycles", "god-nodes") or b"\n" not in raw:
            return QueryResult(
                state="failed", code="query_output_invalid", truncated=True, incomplete=incomplete
            )
        raw = raw[: raw.rfind(b"\n") + 1]
    parsed = parse_query(kind, code, raw, truncated=clipped)
    if kind == "outline" and name in paths and name is not None and "/" in name and parsed.items:
        items = tuple(item for item in parsed.items if item.path == name)
        if items:
            parsed = parsed.model_copy(update={"state": "found", "items": items})
    if parsed.state == "failed" and (code not in (0, 3, 4) or parsed.code is None):
        parsed = parsed.model_copy(update={"code": "query_failed"})
    return parsed.model_copy(update={"incomplete": incomplete})


def query_many(
    repo: Path,
    data_dir: Path,
    repository: str,
    commit: str,
    questions: Sequence[tuple[QueryKind, str | None]],
    *,
    install: str,
    stop: Callable[[], bool] | None = None,
    deadline_s: float = 20.0,
) -> tuple[QueryResult, ...]:
    if len(questions) > 64:
        raise ValueError("too_many_questions")
    if not questions:
        return ()
    try:
        with graph_access(data_dir, wait=False):
            return _query_many_locked(
                repo,
                data_dir,
                repository,
                commit,
                questions,
                install=install,
                stop=stop,
                deadline_s=deadline_s,
            )
    except OSError:
        return tuple(QueryResult(state="failed", code="query_unavailable") for _ in questions)


def _query_many_locked(
    repo: Path,
    data_dir: Path,
    repository: str,
    commit: str,
    questions: Sequence[tuple[QueryKind, str | None]],
    *,
    install: str,
    stop: Callable[[], bool] | None = None,
    deadline_s: float = 20.0,
) -> tuple[QueryResult, ...]:
    deadline = time.monotonic() + deadline_s
    results = [QueryResult(state="failed", code="query_timeout") for _ in questions]
    try:
        stored = GraphStore(data_dir)._read(repository, commit)
        if stored is None:
            return tuple(QueryResult(state="no_match") for _ in questions)
        metadata, graph = stored
        omitted = metadata.omitted
        incomplete = omitted is None or bool(omitted.secret or omitted.too_large or omitted.unreadable)
        paths: set[str] = set()
        if any(kind in ("outline", "importers") for kind, _ in questions):
            data, _ = _graph(graph)
            paths = {str(node["source_file"]) for node in data["nodes"] if node.get("source_file")}
        valid: list[tuple[QueryKind, str | None]] = []
        indexes: list[int] = []
        for i, (kind, name) in enumerate(questions):
            try:
                container_args(install, metadata.image_digest, data_dir.resolve(), kind, name)
            except GraphError as exc:
                results[i] = QueryResult(state="failed", code=exc.code, incomplete=incomplete)
                continue
            if kind in ("outline", "importers") and name is not None:
                matches = {p for p in paths if p == name or ("/" not in name and p.endswith("/" + name))}
                if len(matches) > 1:
                    results[i] = QueryResult(state="ambiguous", incomplete=incomplete)
                    continue
            valid.append((kind, name))
            indexes.append(i)
        if not valid:
            return tuple(results)
        _check_image(metadata.image_digest, deadline, stop)
        with tempfile.TemporaryDirectory(prefix="graph-", dir=data_dir) as temp:
            root = Path(temp)
            root.chmod(0o755)
            source = root / "source"
            if stop is not None and stop():
                raise GraphError("build_stopped")
            if time.monotonic() >= deadline:
                return tuple(results)
            export_snapshot(repo, commit, source, deadline, stop)
            if time.monotonic() >= deadline:
                return tuple(results)
            if len(questions) == 1:
                kind, name = valid[0]
                code, raw, clipped = _run_box(
                    install,
                    metadata.image_digest,
                    source,
                    kind,
                    name,
                    graph=graph,
                    deadline=deadline,
                    stop=stop,
                )
                results[0] = _query_result(kind, name, code, raw, clipped, paths, incomplete)
            else:
                try:
                    box_code, raw, _ = _run_box(
                        install,
                        metadata.image_digest,
                        source,
                        "cycles",
                        None,
                        graph=graph,
                        questions=tuple(valid),
                        deadline=deadline,
                        stop=stop,
                    )
                except GraphError as exc:
                    if exc.code != "build_stopped" or exc.output is None:
                        raise
                    box_code, raw = -2, exc.output
                for index in indexes:
                    results[index] = QueryResult(
                        state="failed",
                        incomplete=incomplete,
                        code="query_timeout" if box_code in (0, -1) else "query_failed",
                    )
                for line in raw.splitlines():
                    try:
                        index, code, encoded, clipped, error = json.loads(line)
                        if type(index) is not int or not 0 <= index < len(valid):
                            continue
                        kind, name = valid[index]
                        results[indexes[index]] = (
                            QueryResult(state="failed", code="query_timeout", incomplete=incomplete)
                            if error == "query_timeout"
                            else _query_result(
                                kind,
                                name,
                                code,
                                base64.b64decode(encoded, validate=True),
                                clipped,
                                paths,
                                incomplete,
                            )
                        )
                    except (ValueError, TypeError):
                        continue
        return tuple(results)
    except GraphError as error:
        code = error.code if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error.code) else "query_failed"
        if code == "build_stopped":
            code = "query_failed"
        return tuple(QueryResult(state="failed", code=code) for _ in questions)
    except OSError:
        return tuple(QueryResult(state="failed", code="query_failed") for _ in questions)


def parse_sources(
    sources: Sequence[tuple[str, bytes]],
    *,
    install: str,
    image: str,
    stop: Callable[[], bool] | None = None,
    deadline_s: float = 60.0,
) -> tuple[SyntaxNode | None, ...]:
    """Phân tích một lô bằng grammar ghim, không mount repo hay chạy mã nguồn."""
    from pydantic import TypeAdapter

    from aegisflow.quality.impact import SyntaxNode

    missing = (None,) * len(sources)
    if not sources:
        return ()
    if len(sources) > 512 or sum(len(source) for _, source in sources) > 8 * 1024 * 1024:
        return missing
    if deadline_s <= 0 or (stop is not None and stop()):
        return missing
    try:
        requests = []
        for language, source in sources:
            try:
                requests.append((language, source.decode()))
            except UnicodeDecodeError:
                requests.append(("unsupported", ""))
        payload = json.dumps(requests).encode()
        if len(payload) > 16 * 1024 * 1024:
            return missing
        script = (Path(__file__).parent.parent / "quality" / "impact-parser.py").read_text()
        code, raw, clipped = _run_box(
            install,
            image,
            Path("/tmp"),
            "cycles",
            None,
            graph=payload,
            parser_script=script,
            deadline=time.monotonic() + min(60.0, deadline_s),
            stop=stop,
        )
        if code or clipped:
            return missing
        try:
            parsed = TypeAdapter(tuple[SyntaxNode | None, ...]).validate_json(raw)
        except ValueError:
            # Cây hỏng không làm mất những nguồn hợp lệ bên cạnh.
            pass
        else:
            return parsed if len(parsed) == len(sources) else missing
        values = json.loads(raw)
        if not isinstance(values, list) or len(values) != len(sources):
            return missing
        result = []
        for value in values:
            try:
                result.append(SyntaxNode.model_validate(value) if value is not None else None)
            except ValueError:
                result.append(None)
        return tuple(result)
    except (GraphError, OSError, ValueError, TypeError):
        return missing
