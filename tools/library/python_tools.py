"""Chép gói Python ngoại tuyến; harness cha giữ nonce ngoài quyền của mẫu."""

import configparser
import csv
import re
import stat
import subprocess
from collections.abc import Callable, Mapping
from email.parser import Parser
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


class Rejected(ValueError):
    pass


def checked(root: Path, name: str) -> Path:
    path = root / name
    if (
        path.is_absolute()
        and not path.is_relative_to(root)
        or any(p in ("", ".", "..") for p in name.split("/"))
        or re.search(r"[\\\x00-\x1f\x7f]", name)
        or any(
            p.startswith(".env")
            or p in (".ssh", ".codex", ".claude", ".gemini", ".agy-profiles")
            for p in path.parts
        )
        or not path.resolve().is_relative_to(root)
    ):
        raise Rejected("tool_path")
    return path


def copy_tools(
    source: Path,
    target: Path,
    packages: Mapping[str, str],
    tree_digest: Callable[[Path], str],
) -> tuple[dict[str, str], str]:
    source = source.absolute()
    checked(source, "METADATA")
    target.mkdir(parents=True, exist_ok=True)
    available = {}
    for info in source.glob("*.dist-info"):
        metadata = checked(source, info.name + "/METADATA")
        if not metadata.is_file():
            continue
        data = Parser().parsestr(metadata.read_text())
        name = canonicalize_name(data.get("Name", ""))
        if name in available:
            raise Rejected("tool_version")
        available[name] = (info, data)
    versions = {}
    # Plugin của harness không thuộc dependency mặc định của pytest.
    roots = {
        **packages,
        **({"anyio": "4.16.0"} if {"pytest", "ruff"} <= packages.keys() else {}),
    }
    pins = {canonicalize_name(k): v for k, v in roots.items()}
    pending = [(k, "==" + v) for k, v in pins.items()]
    environment = {**default_environment(), "extra": ""}
    while pending:
        name, spec = pending.pop()
        if name not in available:
            raise Rejected("tool_missing")
        info, data = available[name]
        version = data.get("Version")
        if name in pins and version != pins[name]:
            raise Rejected("tool_version")
        if not version or not Requirement(name + spec).specifier.contains(
            version, prereleases=True
        ):
            raise Rejected("tool_version")
        if name in versions:
            continue
        versions[name] = version
        entry = checked(source, info.name + "/entry_points.txt")
        scripts = configparser.ConfigParser()
        if entry.is_file():
            scripts.read_string(entry.read_text())
        console = (
            set(scripts["console_scripts"])
            if scripts.has_section("console_scripts")
            else set()
        )
        record = checked(source, info.name + "/RECORD")
        if not record.is_file():
            raise Rejected("tool_missing")
        kept = []
        for row in csv.reader(record.read_text().splitlines()):
            if len(row) != 3:
                raise Rejected("tool_path")
            relative = row[0]
            # Bỏ launcher do trình cài tạo; riêng Ruff chép binary đã kiểm bên dưới.
            if relative in {
                "../../../bin/" + s
                for s in console | ({"ruff"} if name == "ruff" else set())
            }:
                continue
            if (
                name == "greenlet"
                and relative == "../../../include/site/python3.12/greenlet/greenlet.h"
            ):
                continue
            path = checked(source, relative)
            if any(
                p.endswith(".pth")
                or p.split(".")[0] in ("sitecustomize", "usercustomize")
                for p in Path(relative).parts
            ):
                continue
            if not path.is_file():
                raise Rejected("tool_missing")
            kept.append(row)
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
            dest.chmod(stat.S_IMODE(path.stat().st_mode) & 0o755)
        # RECORD gốc băm cả launcher, mà launcher ghi đường dẫn máy cài: chỉ giữ dòng của file đã chép.
        (target / info.name).mkdir(parents=True, exist_ok=True)
        with (target / info.name / "RECORD").open("w", newline="") as output:
            csv.writer(output, lineterminator="\n").writerows(kept)
        for raw in data.get_all("Requires-Dist", ()):
            requirement = Requirement(raw)
            if requirement.marker is None or requirement.marker.evaluate(environment):
                pending.append(
                    (canonicalize_name(requirement.name), str(requirement.specifier))
                )
    if "ruff" in versions:
        environment_root = source.parents[2]
        binary = checked(environment_root, "bin/ruff")
        if not binary.is_file():
            raise Rejected("tool_missing")
        result = subprocess.run(
            [str(binary), "--version"], capture_output=True, timeout=10, check=False
        )
        if (
            result.returncode
            or result.stdout.strip() != ("ruff " + versions["ruff"]).encode()
        ):
            raise Rejected("tool_version")
        (target / "ruff-bin").write_bytes(binary.read_bytes())
        (target / "ruff-bin").chmod(0o755)
    return versions, tree_digest(target)


PYTEST_CONFIG = "[pytest]\naddopts =\n"
HARNESS = r"""
import contextlib, json, os, subprocess, sys
TOOLS = '/workspace/node_modules'
def drop():
    os.setgroups([])
    os.setgid(10001)
    os.setuid(10001)
if len(sys.argv) == 1:
    request = json.load(open('/build/private/request.json'))
    nonce = request.pop('nonce')
    child = subprocess.run([sys.executable, '-I', '-S', __file__, 'worker'],
        input=json.dumps(request), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PATH': '/usr/local/bin:/usr/bin:/bin',
             **({'DATABASE_URL': os.environ['DATABASE_URL']} if 'DATABASE_URL' in os.environ else {})}, preexec_fn=drop)
    if child.returncode != 0:
        sys.exit(70)
    try:
        report = json.loads(child.stdout)
    except ValueError:
        sys.exit(70)
    report['nonce'] = nonce
    with open('/build/private/' + nonce + '.json', 'x') as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump(report, out)
else:
    sys.path.insert(0, TOOLS)
    request = json.load(sys.stdin)
    file, tool = request['file'], request['tool']
    report = {'visited': [], 'diagnostics': [], 'cases': []}
    if tool == 'ruff':
        run = subprocess.run([TOOLS + '/ruff-bin', 'check', '--config', '/skills/ruff.toml',
            '--no-cache', '--no-respect-gitignore', '--ignore-noqa', '--output-format', 'json', file],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if run.returncode not in (0, 1):
            sys.exit(70)
        report['visited'] = [file]
        report['diagnostics'] = [{'id': d['code'] or 'syntax', 'file': d['filename']} for d in json.loads(run.stdout)]
    else:
        import pytest
        sys.path.append('/workspace')
        class Oracle:
            def pytest_runtest_makereport(self, item, call):
                if call.when == 'call' or call.excinfo is not None:
                    case = {'id': item.nodeid,
                        'status': 'skipped' if call.excinfo and call.excinfo.errisinstance(pytest.skip.Exception)
                        else 'failed' if call.excinfo else 'passed',
                        'assertion': call.when == 'call' and call.excinfo is not None
                            and call.excinfo.errisinstance(AssertionError)}
                    previous = next((c for c in report['cases'] if c['id'] == item.nodeid), None)
                    if previous is None:
                        report['cases'].append(case)
                    else:
                        previous['assertion'] = previous['assertion'] and case['assertion']
                        if case['status'] == 'failed':
                            previous['status'] = 'failed'
        with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            status = pytest.main(['-c', '/skills/pytest.ini', '--rootdir=/workspace', '--noconftest',
                '--confcutdir=/skills', '-p', 'no:cacheprovider', '-p', 'anyio.pytest_plugin', file], plugins=[Oracle()])
        report['visited'] = [file]
        if status not in (0, 1):
            report['cases'] = [{'id': 'collection', 'status': 'failed', 'assertion': False}]
            report['error'] = 'wrong_reason'
    sys.stdout.write(json.dumps(report))
"""
