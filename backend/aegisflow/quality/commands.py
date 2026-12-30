"""Chọn phép kiểm theo cây mã và chuẩn bị bản sao chỉ ghi trong scratch."""

import json
import re
from pathlib import Path

from aegisflow.context.projection import mask_secrets
from aegisflow.quality.scripts import CommandCheck, Need

# Turbopack từ chối node_modules là liên kết ra ngoài gốc dự án, nên `build` chép hẳn thư mục gói.
COPY_EXEC = (
    "import os,shutil,sys;"
    "mode=sys.argv.pop(1);"
    "shutil.copytree('/workspace','/build/project',symlinks=True,"
    "ignore=lambda p,n: ['node_modules'] if p=='/workspace' else []);"
    "source,target='/workspace/node_modules','/build/project/node_modules';"
    "shutil.copytree(source,target,symlinks=True) if mode=='copy' else os.symlink(source,target);"
    "os.chdir('/build/project');os.execvpe(sys.argv[1],sys.argv[1:],os.environ)"
)

# Chỉ chấp nhận vị trí file do trình kiểm báo, không suy từ câu văn.
_LOCATION = re.compile(r"^(.+?)(?:\(\d+,\d+\):\s*error TS\d+|:\d+:\d+(?::|\s|$))")
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_LINT = re.compile(r"\s+\d+:\d+\s+(error|warning)\b")


def _locations(lines: list[str]) -> tuple[tuple[int, str], ...]:
    paths = []
    for index, line in enumerate(lines):
        match = _LOCATION.match(line)
        if match:
            path = match[1]
        else:
            if not line or line[0].isspace():
                continue
            end = index + 1
            error = False
            while end < len(lines) and (diagnostic := _LINT.match(lines[end])):
                error |= diagnostic[1] == "error"
                end += 1
            if not error:
                continue
            path = line
        if path.startswith("/build/project/"):
            path = path.removeprefix("/build/project/")
        elif path.startswith("./"):
            path = path.removeprefix("./")
        paths.append((index, path))
    return tuple(paths)


def diagnostic_paths(output: str) -> tuple[str, ...]:
    return tuple(path for _, path in _locations(_ANSI.sub("", output).splitlines()))


def output_tail(stdout: str, stderr: str) -> str:
    text = mask_secrets((stdout + "\n" + stderr).encode()).decode("utf-8", "replace")
    if len(text) <= 2000:
        return text
    lines = text.splitlines(keepends=True)
    indices = [i for i, _ in _locations(_ANSI.sub("", text).splitlines())]
    selected = {j for i in indices for j in range(i, min(i + 3, len(lines)))}
    selected.update(i for i, line in enumerate(lines) if re.match(r"\s+\d+:\d+\s+error\b", line))
    diagnostics = "".join(lines[j] for j in sorted(selected))
    omitted = "diagnostics_omitted" if len(diagnostics) > 1450 else "output_omitted"
    return (diagnostics or text)[:1450] + f"\n{omitted}\n" + text[-500:]


def applicable(root: Path, checks: tuple[CommandCheck, ...]) -> tuple[CommandCheck, ...]:
    try:
        package = json.loads((root / "package.json").read_bytes())
    except (OSError, ValueError):
        package = None
    next_project = isinstance(package, dict) and any(
        isinstance(package.get(group), dict) and "next" in package[group]
        for group in ("dependencies", "devDependencies")
    )
    selected = []
    for check in checks:
        if check.id == "typecheck":
            if not (root / "tsconfig.json").is_file():
                continue
            if next_project and check.next_argv is not None:
                check = check.model_copy(
                    update={
                        "argv": check.next_argv,
                        "needs": (*check.needs, Need(path="node_modules/next/dist/bin/next")),
                    }
                )
        elif check.id == "lint":
            if not any(path.is_file() for path in root.glob("eslint.config.*")):
                continue
        elif not next_project:
            continue
        selected.append(check)
    return tuple(selected)
