"""Chạy thủ công phép đo Graphify trong Docker; không dùng trong pytest."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
IMAGE = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
LABEL = "aegisflow.install"
RUNNER = r"""
import hashlib,json,os,re,resource,subprocess,sys,time
from pathlib import Path
start=time.monotonic()
p=subprocess.run(["graphify",*sys.argv[1:]],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
out=p.stdout
try:
    parsed=json.loads(out)
    shape=type(parsed).__name__
except (ValueError,UnicodeDecodeError):
    shape="text"
try:
    peak=int(Path('/sys/fs/cgroup/memory.peak').read_text())
except (OSError,ValueError):
    peak=None
graph=Path('/output/graphify-out/graph.json')
data={"exit":p.returncode,"seconds":round(time.monotonic()-start,3),
 "stdout_bytes":len(out),"stderr_bytes":len(p.stderr),"shape":shape,
 "memory_peak_bytes":peak,"child_maxrss_kib":resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
 "no_space":b'no space left on device' in (out+p.stderr).lower(),
 "read_only_error":b'read-only file system' in (out+p.stderr).lower(),
 "permission_error":b'permission denied' in (out+p.stderr).lower(),
 "skipped":b'skip' in (out+p.stderr).lower(),
 "sample_paths":{s:s.encode() in out for s in ('first.py','second.py','dynamic.py','old-caller.py',
    'check_core.py','core.py','api.ts','page.ts','cycle-a.ts','cycle-b.ts')},
 "cache_indicators":{s:s.encode() in out.lower() for s in ('incremental','cache','unchanged','changed')}}
match=re.search(rb'AST cache: (\d+)/(\d+) files served from cache',out)
data['cache_hits_total']=[int(x) for x in match.groups()] if match else None
match=re.search(rb'Incremental: re-extracting (\d+) of (\d+) scanned files',out)
data['incremental_files_total']=[int(x) for x in match.groups()] if match else None
if graph.exists():
    raw=graph.read_bytes(); data['graph_bytes']=len(raw); data['sha256']=hashlib.sha256(raw).hexdigest()
    try:
        g=json.loads(raw); edges=g.get('links',g.get('edges',[])); data['edges']=len(edges)
        data['inferred']=sum(1 for e in edges if str(e.get('confidence','')).upper()=='INFERRED')
        nodes=g.get('nodes',[])
        data['nodes']=len(nodes)
        data['node_source_files']=len({n.get('source_file') for n in nodes if n.get('source_file')})
        data['special_nodes']={s:sum(s in str(n.get('source_file','')) for n in nodes)
            for s in ('broken.py','outside.py','large.py')}
    except (ValueError,TypeError,AttributeError): pass
print(json.dumps(data))
"""


def run(source: Path, volume: str, args: list[str], *, output_size: str | None = None) -> dict:
    name = f"k30-{uuid.uuid4().hex}"
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--label",
        f"{LABEL}={INSTALL}",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--cpus",
        "4",
        "--memory",
        "3g",
        "--pids-limit",
        "128",
        "--tmpfs",
        "/tmp:rw,nosuid,noexec,size=128m",
        "--mount",
        f"type=bind,src={source},dst=/source,readonly",
        "-e",
        "GRAPHIFY_OUT=/output/graphify-out",
        "-e",
        "GRAPHIFY_NO_TIPS=1",
        "--workdir",
        "/source",
        "--entrypoint",
        "python",
    ]
    if output_size:
        cmd += ["--tmpfs", f"/output:rw,nosuid,noexec,size={output_size},uid=10001,gid=10001"]
    else:
        cmd += ["--mount", f"type=volume,src={volume},dst=/output"]
    cmd += [IMAGE, "-c", RUNNER, *args]
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=570, check=False)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
        return {"command": args, "timeout": True, "seconds": round(time.monotonic() - start, 3)}
    try:
        result: dict[str, Any] = json.loads(p.stdout)
    except json.JSONDecodeError:
        result = {"docker_exit": p.returncode, "stdout_bytes": len(p.stdout), "stderr_bytes": len(p.stderr)}
    result["command"] = args
    return result


def volume_create(name: str) -> None:
    subprocess.run(
        ["docker", "volume", "create", "--label", f"{LABEL}={INSTALL}", name], check=True, capture_output=True
    )


def main() -> None:
    records = []
    volumes = []
    with tempfile.TemporaryDirectory(prefix="k30-graph-") as temp:
        root = Path(temp)
        root.chmod(0o755)
        sample = root / "sample"
        shutil.copytree(ROOT / "backend/tests/runtime/fixtures/graph-sample", sample)
        repo = root / "repo"
        repo.mkdir()
        archive = root / "source.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, stdout=stream, check=True)
        with tarfile.open(archive) as tf:
            tf.extractall(repo, filter="data")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        try:
            for label, source in (("sample", sample), ("repo", repo)):
                volume = f"{INSTALL}-{label}"
                volumes.append(volume)
                volume_create(volume)

                def measure(case: str, args: list[str], **kwargs: str) -> dict:
                    result = {"source": label, "case": case, **run(source, volume, args, **kwargs)}  # noqa: B023
                    records.append(result)
                    print(json.dumps(result), flush=True)
                    return result

                measure("initial", ["update", "/source"])
                second_volume = f"{INSTALL}-{label}-second"
                volumes.append(second_volume)
                volume_create(second_volume)
                repeat = {
                    "source": label,
                    "case": "repeat",
                    **run(source, second_volume, ["update", "/source"]),
                }
                records.append(repeat)
                print(json.dumps(repeat), flush=True)
                comparison_code = (
                    "import json,pathlib; "
                    "a=json.loads(pathlib.Path('/one/graphify-out/graph.json').read_bytes()); "
                    "b=json.loads(pathlib.Path('/two/graphify-out/graph.json').read_bytes()); "
                    "canon=lambda xs:{json.dumps(x,sort_keys=True) for x in xs}; "
                    "print(json.dumps({'different_keys':sorted(k for k in a.keys()|b.keys() "
                    "if a.get(k)!=b.get(k)), 'unordered_differences':{k: "
                    "[len(canon(a.get(k,[]))-canon(b.get(k,[]))), "
                    "len(canon(b.get(k,[]))-canon(a.get(k,[])))] "
                    "for k in ('nodes','links') if isinstance(a.get(k),list) "
                    "and isinstance(b.get(k),list)}}))"
                )
                comparison_name = f"k30-{uuid.uuid4().hex}"
                comparison_command = [
                    "docker",
                    "run",
                    "--rm",
                    "--name",
                    comparison_name,
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--cpus",
                    "4",
                    "--memory",
                    "3g",
                    "--pids-limit",
                    "128",
                    "--label",
                    f"{LABEL}={INSTALL}",
                    "--mount",
                    f"type=volume,src={volume},dst=/one,readonly",
                    "--mount",
                    f"type=volume,src={second_volume},dst=/two,readonly",
                    "--entrypoint",
                    "python",
                    IMAGE,
                    "-c",
                    comparison_code,
                ]
                try:
                    compared = subprocess.run(
                        comparison_command, capture_output=True, text=True, timeout=570, check=False
                    )
                    comparison = {"source": label, "case": "comparison", "exit": compared.returncode}
                    if compared.returncode == 0:
                        comparison.update(json.loads(compared.stdout))
                except subprocess.TimeoutExpired:
                    subprocess.run(["docker", "rm", "-f", comparison_name], capture_output=True, check=False)
                    comparison = {"source": label, "case": "comparison", "timeout": True}
                records.append(comparison)
                print(json.dumps(comparison), flush=True)
                symbols = {
                    "sample": ("changed", "duplicate", "missing_symbol", "core.py"),
                    "repo": (
                        "finish_failure",
                        "__init__",
                        "missing_symbol_xyz",
                        "backend/aegisflow/orchestration/worker.py",
                    ),
                }[label]
                for command in ("affected", "callers", "tests", "def"):
                    for case, symbol in zip(("found", "ambiguous", "missing"), symbols[:3], strict=True):
                        measure(
                            f"{command}-{case}",
                            [command, symbol, "--graph", "/output/graphify-out/graph.json"],
                        )
                for command in ("outline", "importers"):
                    for case, symbol in (
                        ("found", symbols[3]),
                        ("missing", "not_present.py"),
                        ("ambiguous", "same.py" if label == "sample" else "__init__.py"),
                    ):
                        measure(
                            f"{command}-{case}",
                            [command, symbol, "--graph", "/output/graphify-out/graph.json"],
                        )
                for command in ("god-nodes", "cycles"):
                    measure(command, [command, "--graph", "/output/graphify-out/graph.json", "--json"])
                if label == "sample":
                    for command in ("affected", "callers", "tests"):
                        measure(
                            f"{command}-no-hits",
                            [command, "left_value", "--graph", "/output/graphify-out/graph.json"],
                        )
                    measure(
                        "deleted-callers",
                        ["callers", "removed", "--graph", "/output/graphify-out/graph.json"],
                    )
                    measure(
                        "shared-affected",
                        ["affected", "Shared", "--graph", "/output/graphify-out/graph.json"],
                    )
                measure("update-path-missing", ["update", "/source/not_present"])
                for command in (
                    "affected",
                    "callers",
                    "tests",
                    "def",
                    "outline",
                    "importers",
                    "god-nodes",
                    "cycles",
                ):
                    positional = [] if command in ("god-nodes", "cycles") else [symbols[0]]
                    measure(
                        f"{command}-graph-missing",
                        [command, *positional, "--graph", "/output/not-found.json"],
                    )
                modified = source / ("core.py" if label == "sample" else "backend/aegisflow/__init__.py")
                with modified.open("a", encoding="utf8") as f:
                    f.write("\n# thay đổi thử\n")
                measure("one-file-change", ["update", "/source"])
                if label == "sample":
                    broken = source / "broken.py"
                    broken.write_text("def broken(:\n", encoding="utf8")
                    measure("broken", ["update", "/source"])
                    broken.unlink()
                    (source / "outside.py").symlink_to("/etc/passwd")
                    measure("symlink", ["update", "/source"])
                    (source / "outside.py").unlink()
                    (source / "large.py").write_text("# large\n" * 2_000_000, encoding="utf8")
                    measure("large", ["update", "/source"])
                    (source / "large.py").unlink()
                    measure("full-disk", ["update", "/source"], output_size="64k")
            empty = root / "empty"
            empty.mkdir()
            empty.chmod(0o755)
            records.append(
                {
                    "source": "empty",
                    "case": "empty",
                    **run(empty, volumes[0], ["update", "/source"], output_size="16m"),
                }
            )
            print(json.dumps(records[-1]), flush=True)
        finally:
            for volume in volumes:
                subprocess.run(["docker", "volume", "rm", volume], capture_output=True, check=False)
    target = Path(os.environ.get("GRAPH_TRIAL_RESULT", "/tmp/aegisflow-graph-trial.json"))
    target.write_text(json.dumps({"revision": revision, "records": records}, indent=2), encoding="utf8")


INSTALL = f"k30-{uuid.uuid4().hex[:12]}"
if __name__ == "__main__":
    main()
