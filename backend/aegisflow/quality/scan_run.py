"""Chạy bộ quét trong sandbox riêng."""

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from aegisflow.context.source_tree import SourceTree
from aegisflow.quality.checks_config import ChecksConfig
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.scan_image import ScanTools, ensure_scan_image
from aegisflow.quality.security import ScanPaths, SecurityReceipt, ToolRun, read_range, scan
from aegisflow.runtime.checkout import checkout
from aegisflow.runtime.docker import CAP, Docker
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
from aegisflow.runtime.tree import import_tree


def _git(*args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
    try:
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *args),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ReportRejected("range") from None


def run_scan(
    docker: Docker,
    clone: Path,
    *,
    tools: ScanTools,
    checks: ChecksConfig,
    rules_dir: Path,
    base_sha: str,
    head_sha: str,
    install_id: str,
    owner: str,
) -> SecurityReceipt:
    facts = read_range(clone, base_sha, head_sha)
    grant = Grant(
        install_id=install_id,
        attempt_id=uuid4().hex,
        request_id=owner,
        generation=0,
        policy_epoch=0,
        writable=False,
    )
    snapshot = None
    box = None
    build = None
    container = None
    try:
        with tempfile.TemporaryDirectory(prefix="aegisflow-scan-") as directory:
            root = Path(directory)
            bare = root / "repo.git"
            _git("init", "--bare", "-q", str(bare))
            _git("-C", str(bare), "fetch", "--no-tags", "--", str(clone.resolve()), head_sha)
            tree = root / "tree"
            tree.mkdir()
            checkout(SourceTree(clone, head_sha), tree)
            rules = root / "rules"
            rules.mkdir()
            try:
                for config in (checks.gitleaks, checks.semgrep):
                    name = Path(config.ruleset).name
                    data = (rules_dir / name).read_bytes()
                    if hashlib.sha256(data).hexdigest() != config.sha256:
                        raise ValueError
                    (rules / name).write_bytes(data)
                if (rules_dir / "empty").read_bytes() != b"":
                    raise ValueError
                (rules / "empty").write_bytes(b"")
            except (OSError, ValueError):
                raise ReportRejected("ruleset_invalid") from None
            image = ensure_scan_image(docker, tools)
            snapshot = import_tree(docker, root, grant)
            build_dir = root / "build-temp"
            build_dir.mkdir()
            build = import_tree(docker, build_dir, grant)
            spec = build_spec(grant, snapshot, Limits(), image=image).model_copy(
                update={"scratch_volume": None}
            )
            container = "scan-" + uuid4().hex
            box = Sandbox(docker, container, None)
            docker.run(
                "create",
                "--pull",
                "never",
                "--name",
                container,
                "--mount",
                f"type=volume,src={build.volume},dst=/build",
                "--entrypoint",
                "python",
                *spec.argv(),
                "-I",
                "-c",
                "import time;time.sleep(86400)",
            )
            docker.run("start", container)
            paths = ScanPaths(
                git_dir="/workspace/repo.git",
                tree="/workspace/tree",
                rules="/workspace/rules",
                report="/build/report",
            )

            def run(argv: tuple[str, ...], timeout: float) -> ToolRun:
                assert box is not None
                result = box.run(
                    (
                        "python",
                        "-I",
                        "-c",
                        "import os,sys;os.dup2(1,2);os.execvp(sys.argv[1],sys.argv[1:])",
                        *argv,
                    ),
                    min(timeout, 600),
                    env={
                        "GIT_CONFIG_COUNT": "1",
                        "GIT_CONFIG_KEY_0": "safe.directory",
                        "GIT_CONFIG_VALUE_0": "*",
                    },
                )
                probe = box.run(
                    (
                        "python",
                        "-I",
                        "-c",
                        "import os,sys;sys.exit(not os.path.lexists(sys.argv[1]))",
                        paths.report,
                    ),
                    10,
                )
                report = None
                if probe.exit_code == 0:
                    try:
                        report = box.read_bytes(paths.report, limit=20 * 1024**2)
                    except Exception:
                        raise ReportRejected("report_invalid") from None
                    finally:
                        box.run(
                            ("python", "-I", "-c", "import os,sys;os.unlink(sys.argv[1])", paths.report), 10
                        )
                return ToolRun(
                    exit_code=result.exit_code,
                    stdout=result.stdout.encode()[:CAP],
                    report=report,
                    timed_out=result.timed_out,
                )

            return scan(run, checks=checks, paths=paths, base_sha=base_sha, head_sha=head_sha, facts=facts)
    finally:
        try:
            if box is not None:
                box.close()
        finally:
            for tree_copy in (build, snapshot):
                if tree_copy is not None and tree_copy.volume in docker.owned("volume"):
                    docker.run("volume", "rm", tree_copy.volume)
