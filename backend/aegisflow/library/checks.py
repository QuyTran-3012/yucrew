"""Chạy check ghim trên hai revision; chỉ trả metadata đã xác thực."""

import json
import re
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from aegisflow.context.source_tree import SourceRejected, SourceTree, is_protected
from aegisflow.contracts.base import Contract
from aegisflow.contracts.library import LibraryCheck, LibraryScope
from aegisflow.library.configuration import (
    PROFILES,
    PROJECT,
    PYTHON_RULES,
    RULES,
    Rejected,
    canonical,
    config_digest,
    copy_tools,
    sha,
)
from aegisflow.library.resolver import Resolution, ResolvedItem
from aegisflow.library.ruff_check import HARNESS as RUFF_HARNESS
from aegisflow.library.ruff_check import copy_python_tools
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
from aegisflow.runtime.tree import TreeRejected, import_tree

State = Literal[
    "passed", "failed", "sample_only", "tool_missing", "tool_changed", "timeout", "oom", "report_invalid"
]


class Finding(Contract):
    rule_id: str
    path: str
    line: int
    new: bool


class CheckResult(Contract):
    id: str
    mode: Literal["advisory", "blocking"]
    state: State
    findings: tuple[Finding, ...] = ()
    omitted: int = 0


class LibraryReport(Contract):
    checks: tuple[CheckResult, ...]


class CheckLimits(Limits):
    max_files: int = 10000
    max_bytes: int = 32 * 1024**2


def _files(
    clone: Path,
    sha: str,
    item: ResolvedItem,
    tool: str,
    limits: CheckLimits,
    scopes: tuple[LibraryScope, ...],
) -> dict[str, bytes]:
    tree = SourceTree(clone, sha)
    selected = []
    for entry in tree.paths():
        path = entry.path
        if (
            entry.kind != "file"
            or is_protected(path)
            or any(
                p in ("node_modules", ".claude", ".codex", ".gemini", ".agy-profiles", ".ssh")
                or p.startswith((".env", ".eslintrc", "eslint.config."))
                for p in Path(path).parts
            )
        ):
            continue
        extensions = (
            (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
            if tool == "eslint"
            else (".py", ".pyi")
            if tool == "ruff"
            else (".js", ".mjs", ".cjs")  # node --check bỏ qua TypeScript dạng module
        )
        folders = [s.path for s in scopes if s.path == "." or path.startswith(s.path + "/")]
        longest = max(folders, key=lambda p: 0 if p == "." else len(p), default=None)
        if not path.endswith(extensions) or not any(s.path == longest for s in item.scopes):
            continue
        selected.append(entry)
    if (
        tree.ignored
        or len(selected) > limits.max_files
        or sum(e.size or 0 for e in selected) > limits.max_bytes
    ):
        raise ValueError("source_limit")
    return {e.path: tree.read(e.path, max_bytes=limits.max_bytes) for e in selected}


def _lines(data: bytes) -> list[str]:
    return re.split(r"\r\n|[\n\r\u2028\u2029]", data.decode("utf8"))


def _compare(
    base: dict[str, bytes],
    head: dict[str, bytes],
    before: list[dict],
    after: list[dict],
    baseline: bool,
) -> tuple[tuple[Finding, ...], bool, int]:
    # Rename chỉ khi file gốc biến mất; Counter giữ số bản sao finding.
    deleted: dict[str, list[str]] = {}
    for path in sorted(base.keys() - head.keys()):
        deleted.setdefault(sha(base[path]), []).append(path)
    aliases = {}
    for path in sorted(head.keys() - base.keys()):
        candidates = deleted.get(sha(head[path]), [])
        if candidates:
            aliases[path] = candidates.pop(0)

    def key(f: dict, files: dict[str, bytes], path: str) -> tuple[str, str, str]:
        lines = _lines(files[f["path"]])
        # Bỏ dòng trắng để thêm khoảng trống không đổi danh tính lỗi.
        index = f["line"] - 1
        context = [line for line in lines[max(0, index - 1) : index + 2] if line.strip()]
        return f["rule_id"], path, sha(canonical(context))

    counts = Counter(key(f, base, f["path"]) for f in before)
    findings = []
    failed = False
    for f in after:
        path = aliases.get(f["path"], f["path"])
        identity = key(f, head, path)
        new = counts[identity] == 0
        if not new:
            counts[identity] -= 1
        failed |= new or not baseline
        findings.append(Finding(**f, new=new))
    if len(findings) > 200:
        # Lỗi mới phải còn lại khi cắt bớt.
        findings.sort(key=lambda finding: not finding.new)
    return tuple(findings[:200]), failed, max(0, len(findings) - 200)


def _validate(data: bytes, nonce: str, files: dict[str, bytes]) -> list[dict]:
    report = json.loads(data)
    if not isinstance(report, dict) or set(report) != {"nonce", "diagnostics"} or report["nonce"] != nonce:
        raise ValueError("report_invalid")
    rows = report["diagnostics"]
    if not isinstance(rows, list) or len(rows) > 100000:
        raise ValueError("report_invalid")
    for f in rows:
        if (
            not isinstance(f, dict)
            or set(f) != {"rule_id", "path", "line"}
            or not isinstance(f["rule_id"], str)
            or not re.fullmatch(r"[A-Za-z0-9@_/-]{1,200}", f["rule_id"])
            or not isinstance(f["path"], str)
            or f["path"] not in files
            or type(f["line"]) is not int
            or not 1 <= f["line"] <= len(_lines(files[f["path"]]))
        ):
            raise ValueError("report_invalid")
    return rows


def _run(
    docker: Docker,
    root: Path,
    files: dict[str, bytes],
    check: LibraryCheck,
    tool: str,
    grant: Grant,
    image: str,
    tools: Path,
    stop: Callable[[], bool],
    limits: Limits,
) -> tuple[State, list[dict]]:
    snapshots = []
    box = None
    try:
        workspace = root / "workspace"
        workspace.mkdir()
        for path, data in files.items():
            dest = workspace / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        scripts = root / "scripts"
        scripts.mkdir()
        (scripts / "node_modules").mkdir()
        (scripts / "project.cjs").write_text(PROJECT)
        if tool == "ruff":
            (scripts / "ruff.py").write_text(RUFF_HARNESS)
            (scripts / "ruff.toml").write_text(
                'target-version = "py312"\n[lint]\nselect = ' + json.dumps(PYTHON_RULES[check.id]) + "\n"
            )
        # Tool tree được nhập vào volume riêng, không bind mount host.
        snapshots.append(import_tree(docker, workspace, grant, image=image))
        snapshots.append(import_tree(docker, tools, grant, image=image))
        snapshots.append(import_tree(docker, scripts, grant, image=image))
        spec = build_spec(grant, snapshots[0], limits, image=image, skills=snapshots[2])
        # dependencies của K08 chỉ cho /workspace; mount /skills được thêm từ ID volume sở hữu.
        args = [a + ",volume-nocopy" if a.endswith("dst=/build") else a for a in spec.argv()]
        args[args.index("--user") + 1] = "0:0"
        args[-1:-1] = ["--mount", f"type=volume,src={snapshots[1].volume},dst=/skills/node_modules,readonly"]
        assert spec.scratch_volume is not None
        docker.run("volume", "create", *docker.labels(role="scratch"), spec.scratch_volume)
        box = Sandbox(docker, "library-check-" + uuid4().hex, spec.scratch_volume)
        docker.run(
            "create",
            *docker.labels(role="sandbox"),
            "--name",
            box.container,
            "--log-driver",
            "none",
            "--cap-add",
            "SETUID",
            "--cap-add",
            "SETGID",
            "--cap-add",
            "KILL",
            *args,
        )
        docker.run("start", box.container)
        nonce = uuid4().hex
        request = canonical(
            {
                "nonce": nonce,
                "tool": tool,
                "files": sorted(files),
                "rules": RULES.get(check.id, {}),
                "version": check.tool_version,
            }
        )
        docker.run(
            "exec",
            "-i",
            "--user",
            "0:0",
            box.container,
            "python",
            "-I",
            "-c",
            "import os,sys;os.mkdir('/build/private',0o700);"
            "open('/build/private/request.json','wb').write(sys.stdin.buffer.read())",
            stdin=request,
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            command = (
                ("python", "-I", "-S", "/skills/ruff.py")
                if tool == "ruff"
                else ("node", "/skills/project.cjs")
            )
            future = pool.submit(box.run, command, min(check.timeout_s, 600))
            while not future.done():
                if stop():
                    box.close()
                    return "timeout", []
                wait((future,), timeout=0.05)
            out = future.result()
        if out.timed_out:
            return "timeout", []
        events = box.run(
            (
                "python",
                "-I",
                "-c",
                "print(open('/sys/fs/cgroup/memory.events').read().split('oom_kill ')[1].split()[0])",
            ),
            10,
        )
        if int(events.stdout.strip()):
            return "oom", []
        if tool == "ruff" and out.exit_code == 71 and not out.truncated:
            return "tool_changed", []
        if out.exit_code != 0 or out.truncated:
            return "report_invalid", []
        raw = box.read_bytes("/build/private/" + nonce + ".json", limit=8 * 1024**2)
        return "passed", _validate(raw, nonce, files)
    finally:
        if box is not None:
            box.close()
        for snapshot in reversed(snapshots):
            if snapshot.volume in docker.owned("volume"):
                docker.run("volume", "rm", snapshot.volume)


class _Stopped(InterruptedError):
    pass


class _RunDocker(Docker):
    """Nhãn riêng để bộ hủy không chạm tài nguyên của lượt khác."""

    def __init__(self, source: Docker, cancelled: threading.Event):
        self.source, self.cancelled = source, cancelled
        self.install_id, self.tag = source.install_id, uuid4().hex
        self.started = False

    def labels(self, **kv: str) -> list[str]:
        return self.source.labels(library_run=self.tag, **kv)

    def owned(self, kind: str, **kv: str) -> tuple[str, ...]:
        return self.source.owned(kind, library_run=self.tag, **kv)

    def run(self, *args: str, **kwargs):
        if self.cancelled.is_set() and (
            args[0] in ("create", "start", "exec") or args[:2] == ("volume", "create")
        ):
            raise _Stopped()
        if args[0] == "create" or args[:2] == ("volume", "create"):
            self.started = True
        return self.source.run(*args, **kwargs)


@contextmanager
def _cancellation(docker: Docker, stop: Callable[[], bool]):
    cancelled, finished = threading.Event(), threading.Event()
    scoped = _RunDocker(docker, cancelled)

    def watch():
        while not finished.wait(0.025):
            if cancelled.is_set() or stop():
                cancelled.set()
                for container in scoped.owned("container") if scoped.started else ():
                    docker.run("rm", "-f", container, check=False)

    if stop():
        cancelled.set()
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        yield scoped, cancelled.is_set
    finally:
        finished.set()
        watcher.join()
        for kind, command in (("container", ("rm", "-f")), ("volume", ("volume", "rm"))):
            for identifier in scoped.owned(kind) if scoped.started else ():
                docker.run(*command, identifier)


def run_library_checks(
    docker: Docker,
    clone: Path,
    *,
    base_sha: str,
    head_sha: str,
    resolution: Resolution,
    tools_dir: Path | None,
    grant: Grant,
    stop: Callable[[], bool],
    limits: Limits | None = None,
) -> LibraryReport:
    if not any(item.kind == "check" for item in resolution.items):
        return LibraryReport(checks=())
    with _cancellation(docker, stop) as (scoped, cancelled):
        return _checks(
            scoped,
            clone,
            base_sha=base_sha,
            head_sha=head_sha,
            resolution=resolution,
            tools_dir=tools_dir,
            grant=grant,
            stop=cancelled,
            limits=limits,
        )


def _checks(
    docker: Docker,
    clone: Path,
    *,
    base_sha: str,
    head_sha: str,
    resolution: Resolution,
    tools_dir: Path | None,
    grant: Grant,
    stop: Callable[[], bool],
    limits: Limits | None = None,
) -> LibraryReport:
    results = []
    scopes = tuple(
        s
        for group in (*resolution.items, *resolution.omitted, *resolution.available_templates)
        for s in group.scopes
    )
    bound = CheckLimits(**(limits.model_dump() if limits else {}))
    for item in resolution.items:
        if item.kind != "check":
            continue
        try:
            check = LibraryCheck.model_validate_json(item.text)
            if item.mode not in (None, "advisory", "blocking"):
                raise ValueError("mode_invalid")
        except ValueError:
            results.append(CheckResult(id=item.reference.item_id, mode="advisory", state="report_invalid"))
            continue
        mode = check.mode
        if item.mode in ("advisory", "blocking"):
            mode = item.mode
        state: State = "report_invalid"
        findings, omitted = (), 0
        tool = (
            "eslint"
            if check.tool == "eslint"
            else "ruff"
            if check.tool == "ruff" and check.argv == ("ruff", "check")
            else "node-check"
            if check.tool != "ruff" and check.argv == ("node", "--check")
            else None
        )
        if tool is None:
            state = "sample_only"
        elif stop():
            state = "timeout"
        elif (
            tools_dir is None
            or not tools_dir.is_absolute()
            or not (tools_dir / ("python" if tool == "ruff" else "node_modules")).is_dir()
        ):
            state = "tool_missing"
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="aegisflow-library-") as directory:
                    root = Path(directory)
                    tools = root / "tools"
                    # Cùng closure npm với profile mẫu của stack.
                    profile = item.scopes[0].stack_id if item.scopes else ""
                    packages = PROFILES.get("node" if profile == "nodejs" else profile)
                    if (
                        packages is None
                        or tool == "eslint"
                        and check.id not in RULES
                        or tool == "ruff"
                        and ("ruff" not in packages or check.id not in PYTHON_RULES)
                    ):
                        raise ValueError("config_invalid")
                    if tool == "ruff":
                        # Mỗi profile Python có mã băm riêng nên có cây riêng.
                        digest = copy_python_tools(tools_dir / "python" / profile, tools, check.tool_version)
                        versions = {}
                    else:
                        versions, digest = copy_tools(tools_dir / "node_modules", tools, packages, stop=stop)
                    if (
                        digest != check.tool_digest
                        or (tool == "eslint" and versions.get("eslint") != check.tool_version)
                        or config_digest(tool) != check.config_digest
                        or not check.image_digest
                    ):
                        state = "tool_changed"
                    else:
                        image = "sha256:" + check.image_digest
                        found = docker.run("image", "inspect", "--format", "{{.Id}}", image, check=False)
                        if found.returncode or found.stdout.decode().strip() != image:
                            state = "tool_missing" if found.returncode else "tool_changed"
                        else:
                            current = grant.model_copy(update={"writable": False, "attempt_id": uuid4().hex})
                            base = _files(clone, base_sha, item, tool, bound, scopes)
                            head = _files(clone, head_sha, item, tool, bound, scopes)
                            runs = []
                            run_limits = bound.model_copy(
                                update={"memory_bytes": min(bound.memory_bytes, check.memory_mb * 1024**2)}
                            )
                            for files in (base, head):
                                if stop():
                                    state = "timeout"
                                    break
                                sub = root / uuid4().hex
                                sub.mkdir()
                                state, rows = _run(
                                    docker, sub, files, check, tool, current, image, tools, stop, run_limits
                                )
                                if state != "passed":
                                    break
                                runs.append(rows)
                            if len(runs) == 2:
                                findings, failed, omitted = _compare(
                                    base, head, runs[0], runs[1], check.baseline_allowed
                                )
                                state = "failed" if failed else "passed"
            except Rejected as error:
                state = "tool_missing" if str(error) == "tool_missing" else "tool_changed"
            except (DockerError, TreeRejected, SourceRejected, ValueError, OSError, UnicodeError, TypeError):
                state = "timeout" if stop() else "report_invalid"
        results.append(CheckResult(id=check.id, mode=mode, state=state, findings=findings, omitted=omitted))
    return LibraryReport(checks=tuple(results))
