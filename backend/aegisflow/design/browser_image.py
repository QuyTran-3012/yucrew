"""Dựng image Chrome ngoại tuyến từ công cụ có sẵn."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from aegisflow.design.errors import DesignRejected
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import ensure_image

_DEPLOY = Path(__file__).resolve().parents[3] / "deploy/runtime/browser"
_ID = re.compile(r"sha256:[0-9a-f]{64}")
_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...]], str] = {}


@dataclass(frozen=True)
class BrowserTools:
    chrome: Path
    node: Path
    playwright: Path
    axe: Path
    fonts: tuple[Path, ...]


@dataclass(frozen=True)
class BrowserImage:
    id: str
    browser_version: str


def _reject() -> NoReturn:
    raise DesignRejected("browser_missing")


def _ldd(path: Path) -> tuple[Path, ...]:
    try:
        result = subprocess.run(("ldd", str(path)), capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        _reject()
    found: list[Path] = []
    for raw in result.stdout.decode("utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("linux-vdso"):
            continue
        match = re.search(r"(/[\w./+-]+)(?:\s+\([^)]*\))?$", line)
        if "not found" in line or match is None:
            _reject()
        lib = Path(match.group(1))
        if not lib.is_file():
            _reject()
        found.append(lib)
    return tuple(dict.fromkeys(found))


def _tree(root: Path) -> tuple[Path, ...]:
    base = root.resolve()
    if base.is_file():
        return (base,)
    if not base.is_dir():
        _reject()
    result: list[Path] = []
    for path in sorted(base.rglob("*")):
        resolved = path.resolve()
        if not resolved.is_relative_to(base):
            _reject()
        if resolved.is_file():
            result.append(resolved)
        elif not resolved.is_dir():
            _reject()
    return tuple(result)


def _inputs(tools: BrowserTools) -> tuple[tuple[str, Path, int], ...]:
    if not _DEPLOY.is_dir():
        _reject()
    files: list[tuple[str, Path, int]] = []
    for name in ("Dockerfile", "capture.cjs", "compare.cjs", "fonts.conf"):
        path = _DEPLOY / name
        if not path.is_file():
            _reject()
        files.append((name, path, 0o644))
    for executable in (tools.chrome, tools.node):
        if not executable.is_file():
            _reject()
        for lib in _ldd(executable):
            files.append((f"hostlib/{lib.name}", lib, 0o644))
    files.append(("node", tools.node.resolve(), 0o755))
    for name in ("libsoftokn3.so", "libfreebl3.so", "libfreeblpriv3.so", "libnssckbi.so"):
        matches = tuple(Path("/usr/lib").rglob(name))
        if not matches or not matches[0].is_file():
            _reject()
        files.append((f"hostlib/{name}", matches[0].resolve(), 0o644))
    loader = Path("/lib64/ld-linux-x86-64.so.2")
    if not loader.is_file():
        _reject()
    files.append(("loader/ld-linux-x86-64.so.2", loader.resolve(), 0o755))
    chrome_root = tools.chrome.parent
    for path in _tree(chrome_root):
        files.append(
            (
                f"chrome/{path.relative_to(chrome_root.resolve())}",
                path,
                0o755 if path.stat().st_mode & 0o111 else 0o644,
            )
        )
    for path in _tree(tools.playwright):
        files.append((f"playwright/{path.relative_to(tools.playwright.resolve())}", path, 0o644))
    for path in _tree(tools.axe):
        files.append(
            (
                f"axe/{path.name}"
                if path.is_file() and tools.axe.is_file()
                else f"axe/{path.relative_to(tools.axe.resolve())}",
                path,
                0o644,
            )
        )
    for font in tools.fonts:
        for path in _tree(font):
            files.append((f"fonts/{font.name}/{path.relative_to(font.resolve())}", path, 0o644))
    names: set[str] = set()
    result = []
    locations: dict[str, Path] = {}
    for name, path, mode in files:
        if name in names:
            if locations[name] == path.resolve():
                continue
            _reject()
        if not path.is_file():
            _reject()
        names.add(name)
        locations[name] = path.resolve()
        result.append((name, path, mode))
    return tuple(result)


def _build(docker: Docker, tag: str, inputs: tuple[tuple[str, Path, int], ...], base: str) -> None:
    args = (
        "docker",
        "build",
        "--network",
        "none",
        "--pull=false",
        *docker.labels(role="browser-image"),
        "--build-arg",
        f"BASE_IMAGE={base}",
        "--tag",
        tag,
        "-",
    )
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "DOCKER_BUILDKIT": "0"},
        )
        assert process.stdin is not None
        with process.stdin, tarfile.open(fileobj=process.stdin, mode="w|") as archive:
            directories: set[str] = set()
            for name, _, _ in inputs:
                parent = Path(name).parent
                while str(parent) != ".":
                    directories.add(str(parent))
                    parent = parent.parent
            for name in sorted(directories):
                info = tarfile.TarInfo(name + "/")
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = info.mtime = 0
                archive.addfile(info)
            for name, path, mode in inputs:
                info = tarfile.TarInfo(name)
                info.size = path.stat().st_size
                info.mode = mode
                info.uid = info.gid = info.mtime = 0
                with path.open("rb") as source:
                    archive.addfile(info, source)
        if process.wait(timeout=600):
            _reject()
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        _reject()


def _version(docker: Docker, identifier: str) -> str:
    return (
        docker.run(
            "run",
            "--rm",
            "--pull",
            "never",
            *docker.labels(role="browser-version"),
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--entrypoint",
            "/opt/google/chrome/chrome",
            identifier,
            "--version",
            timeout=30,
        )
        .stdout.decode(errors="replace")
        .strip()
    )


def image_for(docker: Docker, tools: BrowserTools) -> str:
    """ID của image có tag là digest đầu vào; chưa có thì dựng, không tải gì."""
    inputs = _inputs(tools)
    base = ensure_image(docker)
    stamps = tuple((name, path.stat().st_size, path.stat().st_mtime_ns) for name, path, _ in inputs)
    cache_key = (base, stamps)
    tag = _CACHE.get(cache_key)
    if tag:
        found = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
        identifier = found.stdout.decode().strip()
        if _ID.fullmatch(identifier):
            return identifier
    digest = hashlib.sha256(base.encode() + b"\0")
    for name, path, _ in inputs:
        digest.update(name.encode() + b"\0")
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    tag = "aegisflow-browser:" + digest.hexdigest()
    checked = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    identifier = checked.stdout.decode().strip()
    if not _ID.fullmatch(identifier):
        _build(docker, tag, inputs, base)
        checked = docker.run("image", "inspect", "--format", "{{.Id}}", tag)
        identifier = checked.stdout.decode().strip()
    if not _ID.fullmatch(identifier):
        _reject()
    _CACHE[cache_key] = tag
    return identifier


def browser_image(docker: Docker, tools: BrowserTools) -> BrowserImage:
    try:
        identifier = image_for(docker, tools)
        return BrowserImage(identifier, _version(docker, identifier))
    except (OSError, ValueError, IndexError, DockerError):
        _reject()
