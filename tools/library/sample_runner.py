"""Kiểm chứng mẫu Library ngoại tuyến; cây mẫu luôn là dữ liệu không tin cậy.

Sandbox giữ mẫu tách khỏi máy và mạng. Nhưng code before/after chạy cùng tiến trình với test,
nên có thể sửa chính `node:assert`: receipt đạt không thay cho người đọc code trước khi duyệt.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import stat
import tempfile
import threading
import time
import tomllib
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

from aegisflow.contracts.artifacts import Verify
from aegisflow.contracts.entities import Scope
from aegisflow.design.browser_image import BrowserTools, image_for
from aegisflow.design.errors import DesignRejected
from aegisflow.library.configuration import (
    CONFIG,
    DATABASE_PROFILES,
    DROP,
    HARNESS,
    PROFILES,
    PYTHON_RULES,
    sample_rules,
)
from aegisflow.library.configuration import config_digest as library_config_digest
from aegisflow.library.loader import LibraryError
from aegisflow.library.receipts import samples as receipt_samples
from aegisflow.library.receipts import subject_digest, template_files
from aegisflow.quality.junit import CaseResult, SuiteResult
from aegisflow.quality.repro import prove_failure
from aegisflow.quality.runner import SuiteReceipt
from aegisflow.runtime.docker import Docker, DockerError, capture
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec
from aegisflow.runtime.tree import import_tree as runtime_import_tree

ROOT = Path(__file__).resolve().parents[2]
_server_spec = importlib.util.spec_from_file_location("library_servers", ROOT / "tools/library/servers.py")
assert _server_spec and _server_spec.loader
servers = importlib.util.module_from_spec(_server_spec)
_server_spec.loader.exec_module(servers)
Rejected = servers.Rejected
database_ready = servers.database_ready
postgres_server = servers.postgres_server
reset_database = servers.reset_database
setup_database = servers.setup_database
PYTHON_TOOLS = ROOT / "backend/.venv/lib/python3.12/site-packages"
_python_spec = importlib.util.spec_from_file_location(
    "library_python_tools", ROOT / "tools/library/python_tools.py"
)
assert _python_spec and _python_spec.loader
python_tools = importlib.util.module_from_spec(_python_spec)
_python_spec.loader.exec_module(python_tools)
TOOLS = ROOT / "web/node_modules"
# Gói NestJS, Vue và Chromium để ngoài repository, chuẩn bị theo docs/operations/library-format.md.
SAMPLE_TOOLS = Path(os.environ.get("YUCREW_SAMPLE_TOOLS") or ROOT / ".library-tools").resolve()
LIBRARY_TOOLS = SAMPLE_TOOLS / "npm/node_modules"
BROWSER = SAMPLE_TOOLS / "browsers/chromium_headless_shell-1248"


def python_profile(profile: str) -> bool:
    return "pytest" in PROFILES.get(profile, {})


def profile_tools(profile: str, override: Path | None) -> Path:
    paths = {
        "rust": SAMPLE_TOOLS / "rust",
        **{kind: SAMPLE_TOOLS / "servers/node_modules" for kind in servers.KINDS if kind != "postgresql"},
        "nestjs": LIBRARY_TOOLS,
        "vue": LIBRARY_TOOLS,
        "prisma": SAMPLE_TOOLS / "prisma/node_modules",
        "playwright": SAMPLE_TOOLS / "playwright/node_modules",
        "jest": SAMPLE_TOOLS / "jest/node_modules",
        "typeorm": SAMPLE_TOOLS / "typeorm/node_modules",
        "drizzle": SAMPLE_TOOLS / "drizzle/node_modules",
    }
    return (
        override
        if override is not None
        else PYTHON_TOOLS
        if python_profile(profile)
        else paths.get(profile, TOOLS)
    )


class OperationFailed(DockerError):
    def __init__(self, error: DockerError, operation: str):
        super().__init__(error.code)
        self.operation = operation

    def __str__(self) -> str:
        return self.code + ":" + self.operation


def import_tree(docker: Docker, *args, **kwargs) -> Snapshot:
    try:
        return runtime_import_tree(docker, *args, **kwargs)
    except DockerError as error:
        raise OperationFailed(error, "import_tree") from None


def canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def runner_digest() -> str:
    paths = (
        "tools/library/sample_runner.py",
        "tools/library/python_tools.py",
        "tools/library/servers.py",
        "backend/aegisflow/library/configuration.py",
        "tools/library/prove.py",
        "tools/library/loader.mjs",
        "tools/library/next.cjs",
        "tools/library/app.cjs",
        "backend/aegisflow/quality/junit.py",
        "backend/aegisflow/quality/repro.py",
        "backend/aegisflow/quality/runner.py",
        "backend/aegisflow/runtime/sandbox.py",
        "backend/aegisflow/runtime/tree.py",
        "backend/aegisflow/design/browser_image.py",
        "deploy/runtime/checks.Dockerfile",
    )
    return sha(canonical({name: sha((ROOT / name).read_bytes()) for name in paths}))


def safe_name(name: str) -> str:
    if (
        not name
        or name.startswith("/")
        or re.search(r"[\\\x00-\x1f\x7f]", name)
        or any(p in ("", ".", "..", ".git") or p.startswith(".env") for p in name.split("/"))
    ):
        raise Rejected("sample_path")
    return name


def read_source(root: Path, name: str) -> bytes:
    parts = (*root.absolute().parts[1:], *safe_name(name).split("/"))
    if any(
        p in (".claude", ".codex", ".gemini", ".agy-profiles", ".ssh") or p.startswith(".env") for p in parts
    ):
        raise Rejected("sample_path")
    try:
        with ExitStack() as stack:
            fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            for part in parts[:-1]:
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, fd)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1048576:
                raise Rejected("sample_path")
            chunks = []
            size = 0
            while chunk := os.read(fd, 65536):
                size += len(chunk)
                if size > 1048576:
                    raise Rejected("sample_path")
                chunks.append(chunk)
            data = b"".join(chunks)
    except OSError:
        raise Rejected("sample_path") from None
    try:
        data.decode("utf8")
    except UnicodeError:
        raise Rejected("sample_encoding") from None
    if b"\r" in data:
        raise Rejected("sample_encoding")
    return data


def build_tree(root: Path, files: Mapping[str, str], *, python: bool = False) -> None:
    if root.is_symlink() or any(p.is_symlink() for p in root.absolute().parents):
        raise Rejected("sample_path")
    for name, content in files.items():
        safe_name(name)
        for part in name.split("/"):
            if python and (
                part
                in (
                    "conftest.py",
                    "pytest.ini",
                    "pyproject.toml",
                    "ruff.toml",
                    ".ruff.toml",
                    "setup.cfg",
                    "tox.ini",
                    "sitecustomize.py",
                    "usercustomize.py",
                )
                or part.endswith(".pth")
            ):
                raise Rejected("sample_config_forbidden")
            if (
                part
                in (
                    "node_modules",
                    ".npmrc",
                    "package.json",
                    "package-lock.json",
                    "next-env.d.ts",
                )
                or part.startswith(
                    (
                        ".eslintrc",
                        ".eslintignore",
                        ".babelrc",
                        ".swcrc",
                        ".prettierrc",
                        "eslint.config.",
                        "tsconfig",
                        "jsconfig",
                        ".pnp.",
                        ".yarn",
                    )
                )
                or ".config." in part
            ):
                raise Rejected("sample_config")
        path = root / name
        current = root
        for part in Path(name).parts:
            current /= part
            if current.is_symlink():
                raise Rejected("sample_path")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf8", newline="\n")


def tree_digest(root: Path) -> str:
    records = []
    for file in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix().encode()):
        if file.is_symlink():
            raise Rejected("tool_path")
        if file.is_file():
            records.append(
                file.relative_to(root).as_posix().encode() + b"\0" + sha(file.read_bytes()).encode() + b"\n"
            )
    return sha(b"".join(records))


def rust_tool_digest(source: Path) -> str:
    vendor = source / "vendor"
    lock = source / "seed/Cargo.lock"
    if not vendor.is_dir() or vendor.is_symlink() or not lock.is_file() or lock.is_symlink():
        raise Rejected("tool_missing")
    return sha(canonical({"vendor": tree_digest(vendor), "lock": sha(lock.read_bytes())}))


def rust_versions(source: Path) -> dict[str, str]:
    try:
        packages = tomllib.loads(read_source(source, "seed/Cargo.lock").decode())["package"]
        versions = {
            name: version
            for name, version in PROFILES["rust"].items()
            if any(p.get("name") == name and p.get("version") == version for p in packages)
        }
    except (ValueError, KeyError, TypeError):
        raise Rejected("tool_version") from None
    if versions != PROFILES["rust"]:
        raise Rejected("tool_version")
    return versions


def copy_tools(source: Path, target: Path, packages: Mapping[str, str]) -> tuple[dict[str, str], str]:
    if any(name in PROFILES["fastapi"] for name in packages):
        try:
            return python_tools.copy_tools(source, target, packages, tree_digest)
        except python_tools.Rejected as error:
            raise Rejected(str(error)) from None
    source = source.resolve()
    target.mkdir(parents=True, exist_ok=True)
    versions: dict[str, str] = {}
    pending: list[tuple[Path, str | None]] = [
        (source / safe_name(name), version) for name, version in packages.items()
    ]
    seen: set[Path] = set()
    while pending:
        package, expected = pending.pop()
        relative = package.relative_to(source)
        real = package.resolve()
        if not real.is_relative_to(source) or not (real / "package.json").is_file():
            raise Rejected("tool_missing")
        metadata = json.loads((real / "package.json").read_bytes())
        version = metadata.get("version")
        if not isinstance(version, str) or expected is not None and version != expected:
            raise Rejected("tool_version")
        versions[relative.as_posix()] = version
        if package in seen:
            continue
        seen.add(package)
        for file in real.rglob("*"):
            rel = file.relative_to(real)
            if "node_modules" in rel.parts or any(
                p.startswith(".env") or p in (".npmrc", ".git") for p in rel.parts
            ):
                continue
            resolved = file.resolve()
            if not resolved.is_relative_to(source):
                raise Rejected("tool_path")
            if resolved.is_file():
                dest = target / relative / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(resolved.read_bytes())
                dest.chmod(stat.S_IMODE(resolved.stat().st_mode) & 0o755)
            elif not resolved.is_dir():
                raise Rejected("tool_path")
        for kind in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in metadata.get(kind, {}):
                safe_name(name)
                candidates = (
                    package / "node_modules" / name,
                    *(p / "node_modules" / name for p in package.parents if p.is_relative_to(source)),
                    source / name,
                )
                dep = next((p for p in candidates if (p / "package.json").is_file()), None)
                if dep is None:
                    if kind == "dependencies":
                        raise Rejected("tool_missing")
                else:
                    pending.append((dep, None))
    return versions, tree_digest(target)


def cleanup(docker: Docker, *, owner: str | None = None) -> None:
    for kind, command in (
        ("container", ("rm", "-f")),
        ("volume", ("volume", "rm")),
        ("network", ("network", "rm")),
    ):
        shared = set(docker.owned(kind, owner="library-shared"))
        selected = shared if owner == "library-shared" else set(docker.owned(kind)) - shared
        for identifier in selected:
            try:
                docker.run(*command, identifier)
            except DockerError as error:
                raise OperationFailed(error, "cleanup_" + kind) from None


class SharedDocker(Docker):
    def labels(self, **kv: str) -> list[str]:
        return super().labels(**{**kv, "owner": "library-shared"})


class SharedTools:
    def __init__(self, docker: Docker, temp: Path):
        self.docker = SharedDocker(docker.install_id)
        self.temp = temp
        self.cache: dict[tuple[str, Path], tuple[dict[str, str], str, Snapshot]] = {}
        self.lock = threading.Lock()

    def get(self, profile: str, source: Path, image: str) -> tuple[dict[str, str], str, Snapshot]:
        with self.lock:
            key = (profile, source.resolve())
            if key not in self.cache:
                grant = Grant(
                    install_id=self.docker.install_id,
                    attempt_id=uuid4().hex,
                    request_id="library",
                    generation=0,
                    policy_epoch=0,
                    writable=False,
                )
                with tempfile.TemporaryDirectory(dir=self.temp, prefix="library-tools-") as directory:
                    tree = Path(directory) / "tools"
                    versions, digest = copy_tools(source, tree, PROFILES[profile])
                    snapshot = import_tree(self.docker, tree, grant, image=image)
                self.cache[key] = (versions, digest, snapshot)
            return self.cache[key]


@contextmanager
def shared_tools(docker: Docker, temp: Path):
    shared = SharedTools(docker, temp)
    try:
        yield shared
    finally:
        cleanup(shared.docker, owner="library-shared")


def image_id(docker: Docker, postgres: bool = False) -> str:
    content = (ROOT / "deploy/runtime/checks.Dockerfile").read_bytes()
    tag = "postgres:17" if postgres else "aegisflow-sandbox:" + sha(content)
    try:
        result = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    except DockerError as error:
        raise OperationFailed(error, "image_inspect") from None
    image = result.stdout.decode().strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise Rejected("image_missing")
    return image


def rust_image_id(docker: Docker) -> str:
    result = docker.run(
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        "rust:1.100.1-slim-bookworm",
        check=False,
    )
    image = result.stdout.decode().strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise Rejected("image_missing")
    return image


def browser_binary() -> Path:
    found = sorted(BROWSER.glob("*/chrome-headless-shell"))
    if len(found) != 1:
        raise Rejected("browser_missing")
    return found[0]


def browser_image_id(docker: Docker) -> str:
    """Image của sản phẩm, tag theo nội dung đầu vào, nên hai máy cùng đầu vào ra cùng một bản."""
    try:
        return image_for(
            docker,
            BrowserTools(
                chrome=browser_binary(),
                node=Path(shutil.which("node") or "missing"),
                playwright=TOOLS / "playwright-core",
                axe=TOOLS / "axe-core/axe.min.js",
                fonts=(Path("/usr/share/fonts/truetype/dejavu"),),
            ),
        )
    except DesignRejected:
        raise Rejected("image_missing") from None


@cache
def browser_digest(root: Path) -> str:
    return sha(
        canonical(
            {
                p.relative_to(root).as_posix(): sha(p.read_bytes())
                for p in sorted(root.rglob("*"))
                if p.is_file()
            }
        )
    )


def probe_chromium(docker: Docker) -> dict[str, str]:
    """Mở Chromium một lần trong image và đọc lại chữ của trang; có file chưa chắc đã chạy được."""
    binary = "/browser/" + browser_binary().relative_to(BROWSER).as_posix()
    out = docker.run(
        "run", "--rm", "--pull", "never", "--log-driver", "none", *docker.labels(role="library-probe"),
        "--network", "none", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--cpus", "2", "--memory", "1g", "--pids-limit", "256",
        "--mount", f"type=bind,src={BROWSER},dst=/browser,readonly",
        "--entrypoint", "sh", browser_image_id(docker), "-c",
        f"{binary} --version && {binary} --no-sandbox --dump-dom 'data:text/html,<p>1</p><script>document.body.append(6*7)</script>'",
        check=False, timeout=60,
    )  # fmt: skip
    text = out.stdout.decode("utf8", "replace")
    version = re.search(r"\d+(?:\.\d+){3}", text)
    if out.returncode or version is None or "42</body>" not in text:
        raise Rejected("browser_missing")
    return {"version": version[0], "digest": browser_digest(BROWSER)}


def image_version(
    docker: Docker,
    image: str,
    postgres: bool = False,
    *,
    client: bool = False,
    python: bool = False,
) -> str:
    try:
        return _image_version(docker, image, postgres, client=client, python=python)
    except DockerError as error:
        raise OperationFailed(error, "image_version") from None


def _image_version(
    docker: Docker,
    image: str,
    postgres: bool = False,
    *,
    client: bool = False,
    python: bool = False,
) -> str:
    name = "library-probe-" + uuid4().hex
    try:
        out = docker.run(
            "run",
            "--name",
            name,
            "--log-driver",
            "none",
            *docker.labels(role="library-probe"),
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            "1",
            "--memory",
            "128m",
            "--pids-limit",
            "256",
            "--entrypoint",
            "python" if python else "psql" if client else "postgres" if postgres else "node",
            image,
            "--version",
        )
        match = re.search(r"(?<![0-9])(\d+\.\d+(?:\.\d+)?)", out.stdout.decode())
        version = match[1] if match else None
        if version is None:
            raise Rejected("tool_version")
        if not (
            re.fullmatch(r"3\.12\.\d+", version)
            if python
            else version == "17.12"
            if postgres
            else re.fullmatch(r"22\.\d+\.\d+", version)
        ):
            raise Rejected("tool_version")
        return version
    finally:
        if docker.run(
            "inspect", "--format", "{{.Id}}", name, check=False
        ).stdout.decode().strip() in docker.owned("container"):
            docker.run("rm", "-f", name)


def preflight(docker: Docker, profile: str, tools: Path) -> dict[str, Any]:
    if profile == "rust":
        present, missing = {}, []
        try:
            digest = rust_tool_digest(tools)
            present.update(
                {
                    name: {"version": version, "digest": digest}
                    for name, version in rust_versions(tools).items()
                }
            )
        except (Rejected, OSError):
            missing.extend(PROFILES[profile])
        try:
            image = rust_image_id(docker)
            probe = docker.run(
                "run",
                "--rm",
                *docker.labels(role="library-probe"),
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "10001:10001",
                "--entrypoint",
                "rustc",
                image,
                "--version",
            )
            match = re.match(rb"rustc (1\.100\.1)(?: |\n)", probe.stdout)
            if not match:
                raise Rejected("tool_version")
            present["rustc"] = {"version": match[1].decode(), "digest": image}
        except (Rejected, DockerError):
            missing.append("rustc")
        return {
            "profile": profile,
            "present": present,
            "missing": sorted(missing),
            "state": "draft" if missing else "ready",
        }
    present, missing = {}, []
    packages = {
        **PROFILES[profile],
        **({"anyio": "4.16.0"} if profile == "python" else {}),
    }
    for package, version in packages.items():
        try:
            with tempfile.TemporaryDirectory() as directory:
                versions, digest = copy_tools(tools, Path(directory), {package: version})
            present[package] = {"version": versions[package], "digest": digest}
        except (Rejected, OSError, ValueError):
            missing.append(package)
    for postgres in (False, True) if profile == "postgresql" else (False,):
        key = "python" if python_profile(profile) else "postgresql" if postgres else "node"
        try:
            image = image_id(docker, postgres)
            present[key] = {
                "version": image_version(
                    docker,
                    image,
                    postgres,
                    **({"python": True} if key == "python" else {}),
                ),
                "digest": image,
            }
            if postgres:
                present["psql"] = {
                    "version": image_version(docker, image, True, client=True),
                    "digest": image,
                }
        except (Rejected, DockerError):
            missing.append(key)
    if profile == "nextjs":
        try:
            present["chromium"] = probe_chromium(docker)
        except (Rejected, DockerError, OSError):
            missing.append("chromium")
    return {
        "profile": profile,
        "present": present,
        "missing": sorted(missing),
        "state": "draft" if missing else "ready",
    }


def write_receipt(root: Path, receipt: dict[str, Any]) -> str:
    data = canonical(receipt)
    digest = sha(data)
    directory = root / "receipts"
    if directory.is_symlink():
        raise Rejected("sample_path")
    directory.mkdir(exist_ok=True)
    path = directory / (digest + ".json")
    if path.is_symlink():
        raise Rejected("sample_path")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        if not _receipt_bytes_match(path, digest):
            raise Rejected("receipt_changed") from None
    else:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
    return digest


def _receipt_bytes_match(path: Path, digest: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            return stat.S_ISREG(os.fstat(stream.fileno()).st_mode) and sha(stream.read(1048577)) == digest
    except OSError:
        return False


def verdict(report: dict[str, Any], file: str, expected: str | None, tool: str) -> tuple[bool, str]:
    if file not in report.get("visited", ()):
        return False, "report_missing"
    if tool in ("node", "pytest"):
        if report.get("error"):
            return False, "wrong_reason"
        cases = report.get("cases", ())
        failures = [c for c in cases if c["status"] == "failed"]
        if not cases or tool == "pytest" and not any(c["status"] != "skipped" for c in cases):
            return False, "report_missing"
        if expected is None:
            return (not failures, "passed" if not failures else "assertion_failed")
        parsed = SuiteResult(
            suite=tool,
            cases=tuple(
                CaseResult(
                    id=c["id"],
                    status=c["status"],
                    duration=None,
                    message=None,
                    assertion=c["assertion"],
                )
                for c in cases
            ),
        )
        receipt = SuiteReceipt(
            verify=Verify(
                scope=Scope.TASK,
                snapshot_id="library",
                commands=(),
                suites=(parsed.to_verify(),),
                passed=False,
            ),
            blocked=None,
            failures=((tool, "tests_failed"),),
            cases=((tool, parsed.cases),),
        )
        accepted = prove_failure(receipt, suite=tool, test_id=expected).accepted
    else:
        diagnostics = report.get("diagnostics", ())
        if any(
            re.fullmatch(
                r"TS1[0-9]{3}|TS2307|TS2688|TS2792|TS6053|syntax|invalid-syntax|tool_failed",
                d["id"],
            )
            for d in diagnostics
        ):
            return False, "wrong_reason"
        accepted = (
            not diagnostics
            if expected is None
            else bool(diagnostics) and all(d["id"] == expected and d["file"] == file for d in diagnostics)
        )
    return bool(accepted), "matched" if accepted else "wrong_reason"


def app_verdict(report: dict[str, Any], file: str, expected: str | None) -> tuple[bool, str]:
    phase = report.get("phase")
    if phase == "build_failed":
        # Next kèm `prerender-error` vào mọi lỗi prerender: nó không nói nguyên nhân.
        causes = [slug for slug in report.get("slugs", ()) if slug != "prerender-error"]
        matched = expected is not None and [expected] == ["next-build/" + slug for slug in causes]
        return matched, "matched" if matched else "build_failed"
    if phase != "test":
        return False, "server_failed" if phase == "server_failed" else "report_missing"
    if expected and expected.startswith("next-build/"):
        return False, "wrong_reason"
    return verdict(report, file, expected, "node")


def next_options(content: str) -> dict[str, Any]:
    try:
        options = json.loads(content)
    except (ValueError, TypeError):
        raise Rejected("sample_config") from None
    if not isinstance(options, dict) or set(options) - {
        "cacheComponents",
        "basePath",
        "output",
        "distDir",
    }:
        raise Rejected("sample_config")
    if "cacheComponents" in options and not isinstance(options["cacheComponents"], bool):
        raise Rejected("sample_config")
    if "output" in options and options["output"] not in ("standalone", "export"):
        raise Rejected("sample_config")
    if "basePath" in options and (
        not isinstance(options["basePath"], str)
        or not re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", options["basePath"])
    ):
        raise Rejected("sample_config")
    if "distDir" in options and (
        not isinstance(options["distDir"], str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", options["distDir"])
        or options["distDir"] in (".", "..", "node_modules")
    ):
        raise Rejected("sample_config")
    return options


def validate_report(report: dict[str, Any], nonce: str) -> str | None:
    return None if report.get("nonce") == nonce else "report_forged"


def approve_argv(argv: list[str]) -> None:
    allowed = {
        ("tsc", "--noEmit"),
        ("tsc", "--noEmit", "--strict"),
        ("vue-tsc", "--noEmit"),
        ("vue-tsc", "--noEmit", "--strict"),
        ("eslint",),
        ("ruff", "check"),
        ("cargo", "check", "--offline", "--frozen", "--message-format=json"),
        ("cargo", "test", "--offline", "--frozen", "--no-run", "--message-format=json"),
        ("node", "--test"),
        ("node", "--check"),
        ("psql",),
    }
    if tuple(argv) not in allowed:
        raise Rejected("command_invalid")


def database_sample(profile: str, tool: str) -> bool:
    return profile in DATABASE_PROFILES and tool in ("pytest", "node")


def database_facts(
    docker: Docker,
    image: str,
    config: str,
    server_image: str | None = None,
    kind: str = "postgresql",
) -> tuple[str, str]:
    spec = servers.KINDS[kind]
    server_image = server_image or servers.image_id(docker, kind)
    return (
        sha(canonical({"sandbox": image, kind: server_image})),
        sha(
            canonical(
                {
                    "config": config,
                    "server": spec.model_dump(mode="json"),
                    "socket_readonly": True,
                }
            )
        ),
    )


def case_tool(profile: str) -> str:
    return (
        "cargo-test"
        if profile == "rust"
        else "pytest"
        if python_profile(profile)
        else "psql"
        if profile == "postgresql"
        else "node"
    )


def rust_layout(
    files: Mapping[str, str], target: str, tool: str, expected: str | None
) -> tuple[dict[str, str], str, str | None]:
    """Đặt file của thư viện vào một crate; biên lai vẫn ghi tên và byte của thư viện."""
    if target not in files:
        raise Rejected("sample_config")
    placed = dict(files)
    body = placed.pop(target)
    if target.startswith(("src/", "tests/")):
        inside = target
    elif tool == "rustc":
        inside = "src/lib.rs"
    else:
        stem = re.sub(r"(\.test)?\.rs$", "", target.rsplit("/", 1)[-1])
        inside = "tests/" + re.sub(r"\W", "_", stem) + ".rs"
    if inside in placed:
        raise Rejected("sample_path")
    placed[inside] = body
    if any(
        part in ("Cargo.toml", "Cargo.lock", "build.rs", ".cargo") or part.startswith("rust-toolchain")
        for name in placed
        for part in safe_name(name).split("/")
    ) or any(not re.fullmatch(r"src/(?:[^/]+/)*[^/]+\.rs|tests/[^/]+\.rs", name) for name in placed):
        raise Rejected("sample_config")
    if "src/lib.rs" not in placed:
        modules = sorted(
            {
                match[1]
                for name in placed
                if (match := re.fullmatch(r"src/([a-z][a-z0-9_]*)(?:\.rs|/mod\.rs)", name))
                and match[1] != "main"
            }
        )
        if not modules:
            raise Rejected("sample_config")
        placed["src/lib.rs"] = "".join(f"pub mod {name};\n" for name in modules)
    if expected is not None and expected.startswith(target + "::"):
        expected = inside + expected[len(target) :]
    return placed, inside, expected


def rust_diagnostic_verdict(
    diagnostics: list[tuple[str | None, str, str | None]],
    expected: str | None,
    files: set[str],
) -> bool:
    if expected is None:
        return not diagnostics
    matches = [d for d in diagnostics if d[0] == expected and d[2] in files]
    return bool(matches) and all(d[0] == expected and d[2] in files for d in diagnostics if d[1] == "error")


def rust_assertion_line(body: str, line: int) -> bool:
    """Dòng báo panic phải là một `assert`; tên test đã nằm trong tên luồng của libtest."""
    lines = body.splitlines()
    if not 1 <= line <= len(lines):
        return False
    current = lines[line - 1].split("//", 1)[0]
    return bool(re.search(r"\b(?:debug_)?assert(?:_eq|_ne)?\s*!\s*[(\[{]", current)) and not re.search(
        r"\bpanic(?:_any)?\b", current
    )


def rust_run(box, result, files, target, tool, expected, timeout):
    def run(argv, limit):
        return capture(
            ("docker", "exec", "--workdir", "/build/app", box.container, *argv),
            None,
            limit,
        )

    probe, clipped, expired = run(("rustc", "--version"), 10)
    if expired or clipped or probe.returncode or not re.match(rb"rustc 1\.100\.1(?: |\n)", probe.stdout):
        result["code"] = "tool_version"
        return result
    compiled, truncated, timed_out = run(CONFIG[tool], 180)
    result["limits"] = {
        "timeout_s": timeout,
        "compile_timeout_s": 180,
        "memory_mb": 2048,
        "cpus": 2,
        "pids": 256,
    }
    if timed_out:
        result["code"] = "timeout"
        return result
    if truncated:
        result["code"] = "output_limit"
        return result
    diagnostics = []
    try:
        for line in compiled.stdout.decode("utf8").splitlines():
            message = json.loads(line)
            if message.get("reason") != "compiler-message":
                continue
            item = message["message"]
            if item["level"] not in ("error", "warning"):
                continue
            code = (item.get("code") or {}).get("code")
            spans = [s["file_name"] for s in item["spans"] if s.get("is_primary")]
            diagnostics.append((code, item["level"], spans[0] if len(spans) == 1 else None))
    except (ValueError, KeyError, TypeError):
        result["code"] = "report_invalid"
        return result
    if tool == "rustc":
        accepted = rust_diagnostic_verdict(diagnostics, expected, set(files))
        if compiled.returncode and not any(d[1] == "error" for d in diagnostics):
            accepted = False
        result.update(
            accepted=accepted,
            code=("passed" if expected is None else "matched") if accepted else "wrong_reason",
            seen=[d[0] for d in diagnostics if d[0] and re.fullmatch(r"[A-Za-z0-9_]{1,100}", d[0])],
        )
        return result
    if compiled.returncode:
        result["code"] = "compile_failed"
        return result
    match = re.fullmatch(r"tests/([A-Za-z0-9_-]+)\.rs", target)
    if (
        not match
        or expected is not None
        and not re.fullmatch(re.escape(target) + r"::[A-Za-z_][A-Za-z0-9_:]*", expected)
    ):
        result["code"] = "sample_config"
        return result
    output, truncated, timed_out = run(
        (
            "cargo",
            "test",
            "--offline",
            "--frozen",
            "--test",
            match[1],
            "--",
            "--nocapture",
            "--test-threads=1",
        ),
        timeout,
    )
    if timed_out:
        result["code"] = "timeout"
        return result
    if truncated:
        result["code"] = "output_limit"
        return result
    stdout = output.stdout.decode("utf8", "replace")
    stderr = output.stderr.decode("utf8", "replace")
    cases = re.findall(r"(?m)^test ([A-Za-z_][A-Za-z0-9_:]*) \.\.\. (ok|FAILED|ignored)$", stdout)
    if expected is None:
        accepted = (
            output.returncode == 0
            and any(status == "ok" for _, status in cases)
            and all(status == "ok" for _, status in cases)
        )
    else:
        name = expected.split("::", 1)[1]
        assertion = re.search(
            r"thread '"
            + re.escape(name)
            + r"'(?: \(\d+\))? panicked at "
            + re.escape(target)
            + r":(\d+):\d+:\nassertion .*failed",
            stderr,
        )
        accepted = (
            output.returncode != 0
            and bool(assertion)
            and not any(re.search(r"\bset_hook\b", source) for source in files.values())
            and len(re.findall(r"(?m)^thread '.+'(?: \(\d+\))? panicked at ", stderr)) == 1
            and rust_assertion_line(files[target], int(assertion[1]))
            and cases.count((name, "FAILED")) == 1
            and all(status == "ok" or (case == name and status == "FAILED") for case, status in cases)
        )
    result.update(
        accepted=accepted,
        code=("passed" if expected is None else "matched") if accepted else "wrong_reason",
        seen={
            "cases": len(cases),
            "failed": sum(status == "FAILED" for _, status in cases),
            "panic": bool(re.search(r"panicked at", stderr)),
            "assertion": bool(re.search(r"assertion .*failed", stderr)),
        },
    )
    return result


class AppMode(NamedTuple):
    """Mẫu chạy trong bản chép ghi được; mọi khác biệt giữa các stack nằm ở đây, không ở harness."""

    name: str
    browser: bool = False
    fixed: tuple[tuple[str, str], ...] = ()
    prepare: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    timeout: int = 60
    memory: int = 512

    @property
    def harness(self) -> str:
        return "next.cjs" if self.name == "next" else "app.cjs"


APP_COPY = (
    "import os,shutil; shutil.copytree('/workspace','/build/app',dirs_exist_ok=True,ignore=shutil.ignore_patterns('node_modules')); "
    "\nfor p,ds,fs in os.walk('/build/app'):\n ds[:]=[d for d in ds if d!='node_modules']\n for n in ds+fs: os.chown(os.path.join(p,n),10001,10001)\nos.chown('/build/app',10001,10001)"
)
RUST_MANIFEST = """[package]
name = "sample"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
tokio = { version = "=1.55.1", features = ["rt", "rt-multi-thread", "macros", "sync", "time", "io-util", "net", "test-util"] }
axum = { version = "=0.8.9", default-features = false, features = ["json", "http1", "tokio"] }
tower = { version = "=0.5.3", features = ["util"] }
serde = { version = "=1.0.230", features = ["derive"] }
serde_json = "=1.0.157"
"""
RUST_CARGO_CONFIG = """[source.crates-io]
replace-with = "vendored-sources"

[source.vendored-sources]
directory = "/tools/vendor"
"""


PACKAGE = ("package.json", '{"private":true,"type":"module"}')
PRISMA_CONFIG = """import { defineConfig, env } from 'prisma/config';
export default defineConfig({
  schema: 'prisma/schema.prisma',
  migrations: { path: 'prisma/migrations' },
  datasource: { url: env('DATABASE_URL') },
});
"""
SAMPLE_OPTIONS: dict[str, dict[str, tuple[object, ...]]] = {
    "playwright": {
        "workers": (1, 2),
        "retries": (0, 1, 2),
        "fullyParallel": (True, False),
    },
    "jest": {
        "maxWorkers": (1, 2),
        "restoreMocks": (True, False),
        "resetMocks": (True, False),
    },
}


def sample_options(profile: str, files: Mapping[str, str]) -> dict[str, Any]:
    allowed = SAMPLE_OPTIONS[profile]
    try:
        options = json.loads(files.get(profile + ".options.json", "{}"))
    except ValueError:
        raise Rejected("sample_config") from None
    if not isinstance(options, dict) or any(
        not any(type(value) is type(x) and value == x for x in allowed.get(key, ()))
        for key, value in options.items()
    ):
        raise Rejected("sample_config")
    return options


def playwright_mode(files: Mapping[str, str]) -> AppMode:
    config = {
        "testDir": ".",
        "testMatch": "**/*.spec.ts",
        "workers": 1,
        "retries": 0,
        "reporter": "json",
        "timeout": 10_000,
        "outputDir": "/tmp/playwright-output",
        "use": {"browserName": "chromium", "headless": True},
        **sample_options("playwright", files),
    }
    return AppMode(
        "playwright",
        browser=True,
        fixed=(
            PACKAGE,
            ("playwright.config.ts", f"export default {json.dumps(config)};\n"),
        ),
        env=(("PLAYWRIGHT_BROWSERS_PATH", "/browser"),),
        timeout=90,
        memory=1024,
    )


def jest_mode(files: Mapping[str, str]) -> AppMode:
    config = {
        "transform": {"^.+\\.tsx?$": "@swc/jest"},
        "extensionsToTreatAsEsm": [".ts"],
        "testEnvironment": "node",
        "testMatch": ["**/*.spec.ts", "**/*.spec.mjs"],
        "cacheDirectory": "/tmp/jest-cache",
        "maxWorkers": 1,
        **sample_options("jest", files),
    }
    compiler = {"strict": True, "module": "NodeNext", "moduleResolution": "NodeNext"}
    return AppMode(
        "jest",
        fixed=(
            PACKAGE,
            ("jest.config.json", json.dumps(config)),
            ("tsconfig.json", json.dumps({"compilerOptions": compiler})),
        ),
        env=(
            ("NODE_OPTIONS", "--experimental-vm-modules"),
            # SWC giải nén phần native rồi mới nạp; `/tmp` của hộp cấm chạy file.
            ("SWC_NATIVE_BINDING_CACHE", "/build/app/.swc-cache"),
        ),
    )


PRISMA_MODE = AppMode(
    "prisma",
    fixed=(PACKAGE, ("prisma.config.ts", PRISMA_CONFIG)),
    prepare=("/build/app/node_modules/prisma/build/index.js", "generate"),
    env=(("CHECKPOINT_DISABLE", "1"), ("PRISMA_HIDE_UPDATE_MESSAGE", "1")),
)


def sample_mode(profile: str, tool: str, files: Mapping[str, str], target: str) -> AppMode | None:
    """Chỉ mẫu có test Node mới dựng app; check tĩnh trên cùng file chạy như mọi check khác."""
    if tool == "node" and profile in SAMPLE_OPTIONS:
        if not target.endswith(".test.mjs"):
            raise Rejected("sample_config")
        return playwright_mode(files) if profile == "playwright" else jest_mode(files)
    if tool == "node" and profile == "prisma" and "prisma/schema.prisma" in files:
        return PRISMA_MODE
    if tool == "node" and profile == "nextjs" and any(name.startswith("app/") for name in files):
        return AppMode(
            "next",
            bool(
                re.search(
                    r"['\"](?:playwright-core|@playwright/test)['\"]",
                    files.get(target, ""),
                )
            ),
        )
    return None


def run_config_digest(tool: str, app_mode: AppMode | None) -> str:
    """Nơi duy nhất tính cấu hình của một lượt chạy; `prove` so bằng chứng cũ bằng chính hàm này."""
    if tool in ("rustc", "cargo-test"):
        return sha(
            canonical(
                {
                    "argv": CONFIG[tool],
                    "manifest": RUST_MANIFEST,
                    "cargo_config": RUST_CARGO_CONFIG,
                    "copy": APP_COPY,
                }
            )
        )
    if not app_mode:
        return library_config_digest(tool)
    return sha(
        canonical(
            {
                "harness": HARNESS,
                "drop": DROP,
                "mode": app_mode,
                "loader": (ROOT / "tools/library/loader.mjs").read_text(),
                "argv": ("node", f"/skills/{app_mode.harness}"),
                "app": (ROOT / "tools/library" / app_mode.harness).read_text(),
                **({"browser": browser_digest(BROWSER)} if app_mode.browser else {}),
            }
        )
    )


def test_template_files(base: Path, name: str) -> tuple[dict[str, str], str]:
    """Mẫu test đứng riêng, file phụ trong `<tên>.app/` và file cần chạy.

    Mẫu không tự chạy bằng `node --test` (spec của Jest, Playwright) có `main.test.mjs` trong
    thư mục phụ để gọi công cụ thật."""
    files = {name: read_source(base, name).decode()}
    helper = base / (re.sub(r"(\.(test|spec))?\.[a-z]+$", "", name) + ".app")
    if helper.is_dir():
        for path in sorted(p for p in helper.rglob("*") if p.is_file()):
            inner = path.relative_to(helper).as_posix()
            if inner == name:
                raise Rejected("sample_path")
            files[inner] = read_source(base, path.relative_to(base).as_posix()).decode()
    return files, "main.test.mjs" if "main.test.mjs" in files else name


def template_names(base: Path, item: dict[str, Any]) -> list[str]:
    """Test của mẫu file và các file phụ đứng cạnh nó trong thư mục `.app`."""
    names = [item["test"]]
    helper = base / (item["test"].removesuffix(".test.mjs") + ".app")
    if item["test"].endswith(".test.mjs") and helper.is_dir():
        names.extend(p.relative_to(base).as_posix() for p in sorted(helper.rglob("*")) if p.is_file())
    return names


def execute(
    docker: Docker,
    temp: Path,
    profile: str,
    files: Mapping[str, str],
    target: str,
    tool: str,
    expected: str | None,
    *,
    timeout: int = 30,
    memory: int = 256,
    tools: Path | None = None,
    cwd: str = "samples",
    pins: Mapping[str, str | None] | None = None,
    resources: ExitStack | None = None,
    database: dict[str, str] | None = None,
    version: str | None = None,
    shared: SharedTools | None = None,
    defer_cleanup: bool = False,
    check_id: str | None = None,
) -> dict[str, Any]:
    safe_name(target)
    safe_name(cwd)
    kind = DATABASE_PROFILES.get(profile, "postgresql")
    server_kind = servers.KINDS[kind]
    if not server_kind.setup and any(
        Path(name).name == "setup.sql" or re.search(r"(?:^|/)setup/[0-9]+\.sql$", name) for name in files
    ):
        raise Rejected("sample_config")
    if profile != "rust" and tool in ("cargo-test", "rustc"):
        raise Rejected("command_invalid")
    if profile == "rust":
        if tool not in ("cargo-test", "rustc"):
            raise Rejected("command_invalid")
        rust = rust_layout(files, target, tool, expected)
    app_mode = sample_mode(profile, tool, files, target)
    browser_needed = bool(app_mode and app_mode.browser)
    if app_mode:
        timeout, memory = (
            (max(timeout, 120), 2048) if app_mode.name == "next" else (app_mode.timeout, app_mode.memory)
        )
    if profile not in PROFILES or tool not in CONFIG or not 0 < timeout <= 600 or not 0 < memory <= 8192:
        raise Rejected("command_invalid")
    if tool == "psql" and database is not None and database.get("blocked"):
        raise Rejected("uncertain_result")
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id="library",
        generation=0,
        policy_epoch=0,
        writable=False,
    )
    with tempfile.TemporaryDirectory(dir=temp, prefix="library-a3-") as directory:
        root = Path(directory)
        tree, tooltree, harness = root / "tree", root / "tools", root / "harness"
        tree.mkdir()
        harness.mkdir()
        build_tree(
            tree,
            rust[0] if profile == "rust" else files,
            **({"python": True} if python_profile(profile) else {}),
        )
        if profile == "rust":
            rust_root = profile_tools(profile, tools)
            lock = (
                read_source(rust_root, "seed/Cargo.lock")
                .decode()
                .replace('name = "seed"', 'name = "sample"', 1)
            )
            (tree / "Cargo.toml").write_text(RUST_MANIFEST)
            (tree / "Cargo.lock").write_text(lock)
            (tree / ".cargo").mkdir()
            (tree / ".cargo/config.toml").write_text(RUST_CARGO_CONFIG)
        if app_mode and app_mode.name == "next":
            (tree / "package.json").write_text('{"private":true}')
            options = next_options(files.get("next.options.json", "{}"))
            (tree / "next.config.mjs").write_text("export default " + json.dumps(options) + ";\n")
        (tree / cwd).mkdir(parents=True, exist_ok=True)
        (tree / "node_modules").mkdir()
        image = (
            rust_image_id(docker)
            if profile == "rust"
            else browser_image_id(docker)
            if app_mode and (app_mode.browser or app_mode.name == "next")
            else image_id(docker, tool == "psql")
        )
        dependencies = None
        if profile == "rust":
            versions, tool_digest = (
                rust_versions(rust_root),
                rust_tool_digest(rust_root),
            )
        elif shared is None:
            versions, tool_digest = copy_tools(profile_tools(profile, tools), tooltree, PROFILES[profile])
        else:
            cached_versions, tool_digest, dependencies = shared.get(
                profile, profile_tools(profile, tools), image
            )
            versions = dict(cached_versions)
        python = python_profile(profile)
        if profile == "rust":
            versions["rustc"] = "1.100.1"
        else:
            versions["python" if python else "postgresql" if tool == "psql" else "node"] = image_version(
                docker, image, tool == "psql", **({"python": True} if python else {})
            )
        if browser_needed:
            versions["chromium"] = probe_chromium(docker)["version"]
        if tool == "psql":
            versions["psql"] = image_version(docker, image, True, client=True)
        version_key = {
            "tsc": "typescript",
            "psql": "postgresql",
            "node-check": "node",
            "cargo-test": "rustc",
        }.get(tool, tool)
        if (
            version is not None
            and versions.get(version_key) != version
            and (version_key != "node" or not re.fullmatch(r"22\.\d+\.\d+", version))
        ):
            raise Rejected("tool_version")
        run_argv = ("node", f"/skills/{app_mode.harness}") if app_mode else CONFIG[tool]
        config_digest = run_config_digest(tool, app_mode)
        receipt_image = image.removeprefix("sha256:")
        server_image = None
        if database_sample(profile, tool) or tool == "psql":
            server_image = image if tool == "psql" else servers.image_id(docker, kind)
            receipt_image, config_digest = database_facts(docker, image, config_digest, server_image, kind)
            if kind == "postgresql" and tool != "psql":
                versions[kind] = image_version(docker, server_image, True)
        facts = {
            "tool_digest": tool_digest,
            "image_digest": receipt_image,
            "config_digest": config_digest,
        }
        for key, digest in (pins or {}).items():
            if digest is not None and facts.get(key) != digest:
                raise Rejected("hash_changed")
        result: dict[str, Any] = {
            **facts,
            "versions": versions,
            "argv": list(run_argv),
            "cwd": cwd,
            "expected": expected,
            "samples_digest": sha(canonical(files)),
            "limits": {
                "timeout_s": timeout,
                "memory_mb": 512 if tool == "psql" else memory,
                "cpus": 2 if app_mode else 1,
                "pids": 256,
            },
            "accepted": False,
            "sample_paths": sorted(files),
            "target": target,
            "code": "report_missing",
            "seen": None,
            "output": None,
        }
        if profile == "rust":
            result["vendor_digest"] = tree_digest(rust_root / "vendor")
            result["lock_digest"] = sha(lock.encode())
            result["cwd"] = "build/app"
        lifetime = ExitStack()
        server = None
        operation = "database_prepare"
        try:
            if database_sample(profile, tool):
                assert server_image is not None
                if database is not None and database.get("blocked"):
                    raise Rejected("database_failed")
                if database is not None and resources is not None and server_kind.reuse:
                    if "server" not in database:
                        database["server"] = resources.enter_context(
                            servers.server(docker, root, server_image, grant, kind)
                        )
                    server = database["server"]
                else:
                    server = lifetime.enter_context(servers.server(docker, root, server_image, grant, kind))
                actual_image = docker.run("inspect", "--format", "{{.Image}}", server, check=False)
                if actual_image.returncode:
                    raise Rejected("database_failed")
                if actual_image.stdout.decode().strip() != server_image:
                    raise Rejected("hash_changed")
                reset_database(docker, server, kind)
                setup_database(docker, server, files, target, kind)
            if tool == "psql":
                sql = files[target]
                if any("\\" in content or not name.endswith(".sql") for name, content in files.items()):
                    raise Rejected("sample_config")
                if database is not None and resources is not None and "server" not in database:
                    database["server"] = resources.enter_context(
                        postgres_server(docker, root, image, grant, memory)
                    )
                context = (
                    nullcontext(database["server"])
                    if database is not None and "server" in database
                    else postgres_server(docker, root, image, grant, memory)
                )
                with context as server:
                    reset_database(docker, server)
                    deadline = time.monotonic() + timeout

                    def sql_run(content: str):
                        remaining = deadline - time.monotonic()
                        try:
                            if remaining <= 0:
                                raise DockerError("docker_timeout")
                            return docker.run(
                                "exec",
                                "-i",
                                server,
                                *CONFIG["psql"],
                                stdin=content.encode(),
                                timeout=remaining,
                                check=False,
                            )
                        except DockerError as error:
                            if database is not None:
                                database["blocked"] = "uncertain_result"
                            raise Rejected(
                                "timeout" if error.code == "docker_timeout" else "database_failed"
                            ) from None

                    for name in sorted(files):
                        if name == target:
                            continue
                        if sql_run(files[name]).returncode:
                            database_ready(docker, server)
                            result["code"] = "setup_failed"
                            return result
                    out = sql_run(sql)
                    database_ready(docker, server)
                    states = re.findall(
                        r"ERROR:\s+([A-Z0-9]{5})\b",
                        out.stderr.decode("utf8", "replace"),
                    )
                    result["seen"] = states
                    result["accepted"] = (
                        out.returncode == 0
                        if expected is None
                        else out.returncode != 0
                        and states == [expected]
                        and expected not in ("42601", "42P01", "42501")
                    )
                    result["code"] = "matched" if result["accepted"] else "wrong_reason"
                return result
            if python:
                rules = PYTHON_RULES.get(check_id) if check_id is not None else None
                if tool == "ruff" and rules is None:
                    raise Rejected("config_invalid")
                (harness / "python-harness.py").write_text(python_tools.HARNESS)
                (harness / "pytest.ini").write_text(python_tools.PYTEST_CONFIG)
                (harness / "ruff.toml").write_text(
                    'target-version = "py312"\n[lint]\nselect = ' + json.dumps(rules or ()) + "\n"
                )
            (harness / "harness.cjs").write_text(HARNESS)
            (harness / "rules.json").write_bytes(canonical(sample_rules()))
            (harness / "drop.cjs").write_text(DROP)
            if app_mode:
                (harness / app_mode.harness).write_bytes(
                    (ROOT / "tools/library" / app_mode.harness).read_bytes()
                )
            (harness / "loader.mjs").write_bytes((ROOT / "tools/library/loader.mjs").read_bytes())
            operation = "import_tree"
            helper_image = image_id(docker) if profile == "rust" else image
            snapshot = import_tree(docker, tree, grant, image=helper_image)
            if dependencies is None and profile != "rust":
                dependencies = import_tree(docker, tooltree, grant, image=image)
            scripts = import_tree(docker, harness, grant, image=helper_image)
            browser = import_tree(docker, BROWSER, grant, image=image) if browser_needed else None
            limits = Limits(
                cpus=2 if app_mode or profile == "rust" else 1,
                memory_bytes=(2048 if profile == "rust" else memory) * 1024**2,
                pids=256,
            )
            spec = build_spec(
                grant,
                snapshot,
                limits,
                image=image,
                skills=scripts,
                dependencies=(
                    f"type=volume,src={dependencies.volume},dst=/workspace/node_modules,readonly"
                    if dependencies
                    else None
                ),
            )
            name = "library-box-" + uuid4().hex
            assert spec.scratch_volume is not None
            docker.run("volume", "create", *docker.labels(role="scratch"), spec.scratch_volume)
            box = Sandbox(docker, name, spec.scratch_volume)
            try:
                if profile == "rust":
                    docker.run(
                        "run",
                        "--rm",
                        *docker.labels(role="rust-copy"),
                        "--network",
                        "none",
                        "--read-only",
                        "--cap-drop",
                        "ALL",
                        "--cap-add",
                        "CHOWN",
                        "--security-opt",
                        "no-new-privileges",
                        "--user",
                        "0:0",
                        "--mount",
                        f"type=volume,src={snapshot.volume},dst=/workspace,readonly",
                        "--mount",
                        f"type=volume,src={spec.scratch_volume},dst=/build,volume-nocopy",
                        "--entrypoint",
                        "python",
                        helper_image,
                        "-I",
                        "-c",
                        APP_COPY,
                        timeout=60,
                    )
                    argv = list(spec.argv())
                    argv[-1:-1] = [
                        "--mount",
                        f"type=bind,src={rust_root / 'vendor'},dst=/tools/vendor,readonly",
                        "--env",
                        "HOME=/tmp",
                        "--env",
                        "CARGO_HOME=/tmp/cargo",
                        "--env",
                        "CARGO_TARGET_DIR=/build/app/target",
                        "--env",
                        "CARGO_INCREMENTAL=0",
                        "--entrypoint",
                        "/bin/sleep",
                    ]
                    docker.run(
                        "create",
                        "--name",
                        name,
                        "--log-driver",
                        "none",
                        *argv,
                        "infinity",
                    )
                    docker.run("start", name)
                    return rust_run(box, result, rust[0], rust[1], tool, rust[2], timeout)
                # Parent giữ oracle; chỉ thêm quyền hạ UID cho tiến trình test con.
                argv = list(spec.argv())
                argv[argv.index("--user") + 1] = "0:0"
                argv = [a + ",volume-nocopy" if a.endswith("dst=/build") else a for a in argv]
                if server is not None:
                    argv[-1:-1] = [
                        "--mount",
                        f"type=volume,src={server}-socket,dst=/run/library-db,readonly",
                        "--env",
                        "DATABASE_URL=" + server_kind.url,
                    ]
                if app_mode:
                    argv[-1:-1] = [
                        "--mount",
                        f"type=volume,src={dependencies.volume},dst=/build/app/node_modules,readonly",
                    ]
                if browser is not None:
                    argv[-1:-1] = [
                        "--mount",
                        f"type=volume,src={browser.volume},dst=/browser/chromium_headless_shell-1248,readonly",
                    ]
                operation = "sandbox_create"
                docker.run(
                    "create",
                    "--name",
                    name,
                    "--log-driver",
                    "none",
                    "--cap-add",
                    "SETUID",
                    "--cap-add",
                    "SETGID",
                    "--cap-add",
                    "KILL",
                    *(["--cap-add", "CHOWN"] if app_mode else []),
                    *argv,
                )
                operation = "sandbox_start"
                docker.run("start", name)
                operation = "sandbox_prepare"
                if app_mode:
                    docker.run(
                        "exec",
                        "--user",
                        "0:0",
                        box.container,
                        "python",
                        "-I",
                        "-c",
                        APP_COPY,
                    )
                docker.run(
                    "exec",
                    "--user",
                    "0:0",
                    box.container,
                    "python",
                    "-I",
                    "-c",
                    "import os;os.mkdir('/build/private',0o700)",
                )
                nonce = secrets.token_hex(32)
                request = canonical(
                    {
                        "file": ("/build/app/" if app_mode else "/workspace/") + target,
                        "tool": tool,
                        "nonce": nonce,
                        "profile": profile,
                        "browser": browser_needed,
                        "fixed": dict(app_mode.fixed) if app_mode else {},
                        "prepare": app_mode.prepare if app_mode else (),
                        "env": dict(app_mode.env) if app_mode else {},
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
                    "import sys;open('/build/private/request.json','wb').write(sys.stdin.buffer.read())",
                    stdin=request,
                )
                # Sandbox mặc định bỏ mọi capability: chỉ parent cần hai quyền đổi UID.
                operation = "sample_execute"
                out = box.run(run_argv, timeout, cwd="/workspace/" + cwd)
                if server is not None:
                    database_ready(docker, server, kind)
                if out.timed_out:
                    result["code"] = "timeout"
                    return result
                events = box.run(
                    (
                        "python",
                        "-I",
                        "-c",
                        "print(open('/sys/fs/cgroup/memory.events').read().split('oom_kill ')[1].split()[0])",
                    ),
                    10,
                )
                if events.stdout.strip().isdigit() and int(events.stdout.strip()):
                    result["code"] = "resource_limit"
                    return result
                try:
                    report = json.loads(box.read_bytes("/build/private/" + nonce + ".json"))
                except (DockerError, ValueError):
                    result["code"] = "resource_limit" if out.exit_code not in (0, 70) else "report_missing"
                    return result
                if validate_report(report, nonce):
                    result["code"] = "report_forged"
                    return result
                result["accepted"], result["code"] = (
                    (
                        (False, "generate_failed")
                        if report.get("phase") == "generate_failed"
                        else app_verdict(report, "/build/app/" + target, expected)
                    )
                    if app_mode
                    else verdict(report, "/workspace/" + target, expected, tool)
                )
                # Chỉ lưu ID/chỉ số, không giữ nội dung lỗi hoặc stdout của mẫu.
                result["seen"] = {
                    "visited": ("/build/app/" if app_mode else "/workspace/") + target in report["visited"],
                    "diagnostics": [
                        d["id"]
                        for d in report["diagnostics"]
                        if re.fullmatch(r"[A-Za-z0-9_/-]{1,100}", d["id"])
                    ],
                    "cases": len(report["cases"]),
                    "failed": sum(c["status"] == "failed" for c in report["cases"]),
                }
                if app_mode:
                    result["seen"]["slugs"] = report["slugs"]
                return result
            finally:
                box.close()
        except DockerError as error:
            if not isinstance(error, OperationFailed):
                error = OperationFailed(error, operation)
            if not database_sample(profile, tool):
                raise error from None
            result["code"] = str(error)
            return result
        except Rejected as error:
            if not database_sample(profile, tool):
                raise
            result["code"] = str(error)
            return result
        finally:
            lifetime.close()
            if not defer_cleanup and (tool != "psql" or resources is None):
                cleanup(docker)


def expected_header(content: str) -> str | None:
    match = re.search(r"(?m)^\s*(?://|--|/\*|#)\s*library-expected:\s*([A-Za-z0-9_./:-]+)", content)
    return match[1] if match else None


def fill_template(text: str, placeholders: tuple[str, ...]) -> str:
    for placeholder in placeholders:
        text = text.replace("{{" + placeholder + "}}", "sample")
    if "{{" in text:
        raise Rejected("placeholder_missing")
    return text


def run_library(args: argparse.Namespace, docker: Docker) -> list[dict[str, Any]]:
    with ExitStack() as resources:
        shared = resources.enter_context(shared_tools(docker, ROOT))
        return _run_library(args, docker, resources, {}, shared)


def _run_library(
    args: argparse.Namespace,
    docker: Docker,
    resources: ExitStack,
    database: dict[str, str],
    shared: SharedTools,
) -> list[dict[str, Any]]:
    root = args.library
    stacks = [args.stack] if args.stack else sorted(p.name for p in (root / "stacks").iterdir() if p.is_dir())
    receipts = []
    for stack in stacks:
        base = root / "stacks" / safe_name(stack)
        manifest = json.loads(read_source(base, "stack.yaml"))
        profile = manifest["sample_profile"]
        if profile == "nodejs":
            profile = "node"
        if profile not in PROFILES:
            raise Rejected("profile_unknown")
        if args.command == "preflight":
            report = preflight(docker, profile, profile_tools(profile, args.tools))
            if args.write_receipts:
                write_receipt(
                    root,
                    {
                        "command": "preflight",
                        "runner_digest": runner_digest(),
                        "subject_digest": sha(read_source(base, "stack.yaml")),
                        "date": datetime.now(UTC).date().isoformat(),
                        "profile": report,
                        "argv": [
                            "python" if python_profile(profile) else "node",
                            "--version",
                        ],
                        "cwd": None,
                        "expected": None,
                        "samples": [],
                    },
                )
            receipts.append(report)
            continue
        checks = json.loads(read_source(base, manifest["checks_path"]))
        if args.command == "check":
            objects = checks
        else:
            folder = "cases" if args.command == "case" else "templates"
            objects = []
            for path in sorted((base / folder).glob("*.json")):
                name = path.relative_to(base).as_posix()
                item = json.loads(read_source(base, name))
                objects.append(item)
        selected = [item for item in objects if args.identifier is None or item["id"] == args.identifier]
        if not selected:
            raise Rejected("item_missing")
        for item in selected:
            if args.command == "check":
                approve_argv(item["argv"])
                names = [
                    name for category in ("positive", "negative", "exceptions") for name in item[category]
                ]
                tool = {
                    "typescript": "tsc",
                    "nodejs": "node",
                    "postgresql": "psql",
                }.get(item["tool"], item["tool"])
                if item["argv"] == ["node", "--check"]:
                    tool = "node-check"
            else:
                names = [item["test_template"]] if args.command == "case" else template_names(base, item)
                tool = case_tool(profile)
            source_files = {name: read_source(base, name).decode() for name in names}
            descriptors = receipt_samples(args.command, item, source_files)
            sample_runs = []
            for descriptor in descriptors:
                if args.command == "check":
                    values = {descriptor.target: source_files[descriptor.target]}
                elif args.command == "case":
                    values = {
                        **item[descriptor.kind],
                        descriptor.target: source_files[descriptor.target],
                    }
                else:
                    values = template_files(item, source_files)
                sample_runs.append(
                    (
                        descriptor.kind,
                        values,
                        descriptor.target,
                        tool,
                        descriptor.expected,
                    )
                )
            with tempfile.TemporaryDirectory(dir=ROOT, prefix=".library-a3-") as directory:

                def run_sample(sample, item=item, profile=profile):
                    kind, files, target, tool, expected = sample
                    try:
                        result = execute(
                            docker,
                            Path(directory),
                            profile,
                            files,
                            target,
                            tool,
                            expected,
                            tools=args.tools,
                            timeout=min(item.get("timeout_s", 30), 600),
                            memory=item.get("memory_mb", 256),
                            cwd=item.get("cwd", "samples"),
                            pins={
                                k: (None if getattr(args, "proving", False) else item.get(k))
                                for k in (
                                    "tool_digest",
                                    "image_digest",
                                    "config_digest",
                                )
                            },
                            resources=resources,
                            database=database if tool == "psql" or database_sample(profile, tool) else None,
                            version=item.get("tool_version"),
                            shared=shared,
                            defer_cleanup=getattr(args, "proving", False),
                            **({"check_id": item["id"]} if tool == "ruff" else {}),
                        )
                    except (Rejected, DockerError) as error:
                        result = {
                            "accepted": False,
                            "code": str(error),
                            "expected": expected,
                            "seen": None,
                        }
                    return {"kind": kind, **result}

                jobs = getattr(args, "jobs", 1) if getattr(args, "proving", False) else 1
                if profile in DATABASE_PROFILES or any(sample[3] == "psql" for sample in sample_runs):
                    jobs = 1
                with ThreadPoolExecutor(max_workers=jobs) as pool:
                    try:
                        runs = list(pool.map(run_sample, sample_runs))
                    finally:
                        if (
                            getattr(args, "proving", False)
                            and isinstance(docker, Docker)
                            and not any(sample[3] == "psql" for sample in sample_runs)
                        ):
                            cleanup(docker)
            receipt = {
                "runner_digest": runner_digest(),
                "subject_digest": subject_digest(item),
                "subject": item["id"],
                "date": datetime.now(UTC).date().isoformat(),
                "samples": runs,
                "accepted": all(r["accepted"] for r in runs),
                "format_version": "1.0.0",
            }
            if args.write_receipts:
                write_receipt(root, receipt)
            receipts.append(receipt)
    return receipts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "check", "case", "template", "prove"))
    parser.add_argument("stack", nargs="?")
    parser.add_argument("identifier", nargs="?")
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--tools", type=Path, default=None)
    parser.add_argument("--write-receipts", action="store_true")
    parser.add_argument("--jobs", type=int, default=2, choices=(1, 2, 3))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    docker = Docker("library-" + uuid4().hex)

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        if args.command == "prove":
            import prove

            return prove.prove(args, docker)
        if args.command != "preflight" and args.stack is None:
            raise Rejected("stack_missing")
        results = run_library(args, docker)
        # Không xuất code, stdout hoặc nội dung báo cáo của mẫu.
        print(
            canonical(
                results
                if args.command == "preflight"
                else [
                    {
                        "accepted": r["accepted"],
                        "samples": len(r["samples"]),
                        **(
                            {
                                "code": next(
                                    (
                                        s.get("code", "sample_failed")
                                        for s in r["samples"]
                                        if not s.get("accepted")
                                    ),
                                    "sample_failed",
                                )
                            }
                            if not r["accepted"]
                            else {}
                        ),
                    }
                    for r in results
                ]
            ).decode(),
            end="",
        )
        return int(any(r.get("accepted") is False or r.get("missing") for r in results))
    except (Rejected, DockerError, LibraryError) as error:
        print(
            canonical({"code": error.code if isinstance(error, LibraryError) else str(error)}).decode(),
            end="",
        )
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print('{"code":"input_invalid"}')
        return 1
    except KeyboardInterrupt:
        print('{"code":"interrupted"}')
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)
        cleanup(docker)


if __name__ == "__main__":
    raise SystemExit(main())
