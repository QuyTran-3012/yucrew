"""Tạo ảnh quét bảo mật ngoại tuyến."""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from aegisflow.quality.errors import ReportRejected
from aegisflow.runtime.docker import Docker, DockerError


@dataclass(frozen=True)
class ScanTools:
    gitleaks: Path
    git: Path
    semgrep_venv: Path


# Dấu vết file nguồn → tag ảnh, để không đọc lại vài trăm MB ở mỗi lần quét.
_TAGS: dict[tuple[tuple[str, int, int], ...], str] = {}
_DEPLOY = Path(__file__).resolve().parents[3] / "deploy/runtime"
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_LIBRARY = re.compile(r"(?:[^=]+=>\s+)?(/[^\s(]+)(?:\s+\([^)]*\))?$")


def _reject() -> NoReturn:
    raise ReportRejected("scanner_missing")


def _files(root: Path) -> dict[str, bytes]:
    """Đọc cây thành file thường, không giữ liên kết ra ngoài."""
    root = root.resolve()
    if not root.is_dir():
        _reject()
    result: dict[str, bytes] = {}
    pending = [root]
    seen: set[Path] = set()
    while pending:
        directory = pending.pop()
        real = directory.resolve()
        if real in seen:
            continue
        if not real.is_relative_to(root):
            _reject()
        seen.add(real)
        for path in sorted(real.iterdir(), key=lambda item: item.name):
            target = path.resolve() if path.is_symlink() else path
            if not target.is_relative_to(root):
                _reject()
            if target.is_dir():
                pending.append(target)
            elif target.is_file():
                result[str(path.relative_to(root))] = target.read_bytes()
            else:
                _reject()
    return result


def _site_packages(venv: Path) -> Path:
    matches = tuple(venv.glob("lib/python*/site-packages/semgrep/console_scripts/entrypoint.py"))
    if len(matches) != 1:
        _reject()
    return matches[0].parents[2]


def _sources(tools: ScanTools) -> tuple[tuple[str, int, int], ...]:
    """Mỗi gói có một file RECORD; cài lại gói thì file đó đổi."""
    records = sorted(_site_packages(tools.semgrep_venv).glob("*.dist-info/RECORD"))
    if not records:
        _reject()
    scripts = sorted((_DEPLOY / "scan").iterdir())
    paths = (_DEPLOY / "scan.Dockerfile", *scripts, tools.gitleaks, tools.git, *_ldd(tools.git), *records)
    return tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in paths)


def _ldd(git: Path) -> tuple[Path, ...]:
    try:
        result = subprocess.run(("ldd", str(git)), capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        _reject()
    libraries: list[Path] = []
    for raw in result.stdout.decode("utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("linux-vdso"):
            continue
        if "not found" in line or line == "statically linked":
            _reject()
        match = _LIBRARY.fullmatch(line)
        if match is None:
            _reject()
        path = Path(match.group(1))
        if not path.is_absolute() or not path.is_file() or path.is_dir():
            _reject()
        libraries.append(path)
    if not libraries:
        _reject()
    return tuple(dict.fromkeys(libraries))


def _context(tools: ScanTools) -> dict[str, bytes]:
    scripts = _DEPLOY / "scan"
    context = {
        "Dockerfile": (_DEPLOY / "scan.Dockerfile").read_bytes(),
        "gitleaks": tools.gitleaks.read_bytes(),
        "git-wrapper": (scripts / "git").read_bytes(),
        "git/git": tools.git.read_bytes(),
    }
    for library in _ldd(tools.git):
        context[f"git/lib/{library.name}"] = library.resolve().read_bytes()
    for name, data in _files(_site_packages(tools.semgrep_venv)).items():
        if "__pycache__" not in Path(name).parts:
            context[f"sg/{name}"] = data
    for name in ("semgrep", "pysemgrep"):
        context[f"sg/bin/{name}"] = (scripts / name).read_bytes()
    return context


def _tar(context: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name in sorted(context):
            data = context[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = (
                0o755
                if name in {"gitleaks", "git-wrapper", "git/git", "sg/bin/semgrep", "sg/bin/pysemgrep"}
                else 0o644
            )
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


def _image_id(docker: Docker, tag: str) -> str | None:
    found = docker.run("image", "inspect", "--format", "{{.Id}}", tag, check=False)
    identifier = found.stdout.decode().strip()
    return identifier if found.returncode == 0 and _IMAGE.fullmatch(identifier) else None


def ensure_scan_image(docker: Docker, tools: ScanTools) -> str:
    try:
        key = _sources(tools)
        if (tag := _TAGS.get(key)) and (image := _image_id(docker, tag)):
            return image
        context = _context(tools)
        digest = hashlib.sha256()
        for name in sorted(context):
            data = context[name]
            digest.update(name.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
        tag = "aegisflow-scan:" + digest.hexdigest()
        if (image := _image_id(docker, tag)) is None:
            base = context["Dockerfile"].splitlines()[0].decode("ascii").split()[1]
            docker.run("image", "inspect", base)
            docker.run(
                "build",
                "--network",
                "none",
                "--pull=false",
                *docker.labels(role="scan-image"),
                "--tag",
                tag,
                "-",
                stdin=_tar(context),
                timeout=120,
            )
            image = _image_id(docker, tag) or _reject()
        _TAGS[key] = tag
        return image
    except (DockerError, OSError, ValueError, IndexError):
        _reject()
