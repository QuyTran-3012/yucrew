"""Cây Ruff ghim và harness không tin mã project."""

import shutil
import stat
from email.parser import Parser
from pathlib import Path

from aegisflow.library.configuration import Rejected, tree_digest


def copy_python_tools(source: Path, target: Path, version: str | None) -> str:
    if source.is_symlink() or not source.is_dir() or not (source / "ruff-bin").is_file():
        raise Rejected("tool_missing")
    target.mkdir()
    for path in source.rglob("*"):
        if path.is_symlink():
            raise Rejected("tool_path")
        mode = path.stat().st_mode
        dest = target / path.relative_to(source)
        if stat.S_ISDIR(mode):
            dest.mkdir(exist_ok=True)
        elif stat.S_ISREG(mode):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
            dest.chmod(stat.S_IMODE(mode) & 0o755)
        else:
            raise Rejected("tool_path")
    metadata = list(target.glob("ruff-*.dist-info/METADATA"))
    if len(metadata) != 1 or Parser().parsestr(metadata[0].read_text()).get("Version") != version:
        raise Rejected("tool_version")
    return tree_digest(target)


HARNESS = r"""
import json, os, subprocess, sys
if len(sys.argv) == 1:
    request = json.load(open('/build/private/request.json'))
    nonce = request.pop('nonce')
    def drop():
        os.setgroups([]); os.setgid(10001); os.setuid(10001)
    child = subprocess.run([sys.executable, '-I', '-S', __file__, 'worker'],
        input=json.dumps(request), text=True, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, preexec_fn=drop)
    if child.returncode != 0: sys.exit(child.returncode if child.returncode == 71 else 70)
    diagnostics = json.loads(child.stdout)
    with open('/build/private/' + nonce + '.json', 'x') as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump({'nonce': nonce, 'diagnostics': diagnostics}, out)
else:
    request = json.load(sys.stdin)
    version = subprocess.run(['/skills/node_modules/ruff-bin', '--version'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if version.returncode or version.stdout.strip() != ('ruff ' + request['version']).encode(): sys.exit(71)
    diagnostics = []
    for file in request['files']:
        run = subprocess.run(['/skills/node_modules/ruff-bin', 'check', '--config', '/skills/ruff.toml',
            '--ignore-noqa', '--no-cache', '--no-respect-gitignore', '--output-format', 'json',
            '--', '/workspace/' + file], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if run.returncode not in (0, 1): sys.exit(70)
        for row in json.loads(run.stdout):
            diagnostics.append({'rule_id': row['code'] or 'syntax', 'path': file,
                                'line': row['location']['row']})
    print(json.dumps(diagnostics))
"""
