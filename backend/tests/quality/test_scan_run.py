import json
from pathlib import Path

from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.security import RangeFacts, ScanPaths, ToolRun, scan


def test_semgrep_container_path_is_relative_to_tree() -> None:
    checks = load_checks(Path("."))
    report = json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "semgrep"}},
                    "results": [
                        {
                            "ruleId": "rule",
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": "/workspace/tree/src/example.py"},
                                        "region": {"startLine": 1},
                                    }
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ).encode()

    def run(argv: tuple[str, ...], timeout: float) -> ToolRun:
        if argv[1] in ("version", "--version"):
            version = checks.gitleaks.version if argv[0] == "gitleaks" else checks.semgrep.version
            return ToolRun(exit_code=0, stdout=version.encode(), report=None, timed_out=False)
        if argv[0] == "gitleaks":
            return ToolRun(exit_code=0, stdout=b"1 commits scanned", report=b"[]", timed_out=False)
        return ToolRun(exit_code=0, stdout=b"", report=report, timed_out=False)

    receipt = scan(
        run,
        checks=checks,
        paths=ScanPaths(
            git_dir="/workspace/repo.git",
            tree="/workspace/tree",
            rules="/workspace/rules",
            report="/build/report",
        ),
        base_sha="a" * 40,
        head_sha="b" * 40,
        facts=RangeFacts(commits=1, adding=1),
    )
    assert receipt.status == "done"
    assert receipt.findings[0].file == "src/example.py"


def test_semgrep_version_disables_network_checks() -> None:
    checks = load_checks(Path("."))
    calls: list[tuple[str, ...]] = []

    def run(argv: tuple[str, ...], timeout: float) -> ToolRun:
        calls.append(argv)
        if argv[1] in ("version", "--version"):
            version = checks.gitleaks.version if argv[0] == "gitleaks" else checks.semgrep.version
            return ToolRun(exit_code=0, stdout=version.encode(), report=None, timed_out=False)
        return ToolRun(exit_code=None, stdout=b"", report=None, timed_out=False)

    scan(
        run,
        checks=checks,
        paths=ScanPaths(git_dir="/repo", tree="/workspace/tree", rules="/rules", report="/build/report"),
        base_sha="a" * 40,
        head_sha="b" * 40,
        facts=RangeFacts(commits=1, adding=1),
    )
    version_call = next(call for call in calls if call[:2] == ("semgrep", "--version"))
    assert "--disable-version-check" in version_call
    assert "--metrics=off" in version_call


def test_run_scan_rejects_invalid_range_before_docker(tmp_path: Path) -> None:
    import pytest

    from aegisflow.quality.errors import ReportRejected
    from aegisflow.quality.scan_image import ScanTools
    from aegisflow.quality.scan_run import run_scan
    from aegisflow.runtime.docker import Docker

    with pytest.raises(ReportRejected, match="range"):
        run_scan(
            Docker("scan-test"),
            tmp_path,
            tools=ScanTools(gitleaks=tmp_path, git=tmp_path, semgrep_venv=tmp_path),
            checks=load_checks(Path(".")),
            rules_dir=Path("config/scan"),
            base_sha="bad",
            head_sha="bad",
            install_id="scan-test",
            owner="test",
        )


def _docker_scan(
    tmp_path: Path, wrong_version: bool = False, timeout: bool = False, hidden: bool = False
) -> None:
    import os
    import shutil
    import subprocess
    from uuid import uuid4

    import pytest

    from aegisflow.quality.scan_image import ScanTools
    from aegisflow.quality.scan_run import run_scan
    from aegisflow.runtime.docker import Docker

    semgrep = Path(os.environ.get("YUCREW_TEST_SEMGREP", ""))
    gitleaks = shutil.which("gitleaks")
    git = shutil.which("git")
    if not semgrep.is_file() or not gitleaks or not git or not shutil.which("docker"):
        pytest.skip("Docker or scan tools are missing")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}

    def git_cmd(*args: str) -> str:
        return subprocess.run(
            (
                git,
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@example.invalid",
                "-C",
                str(repo),
                *args,
            ),
            env=env,
            timeout=20,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git_cmd("init", "-q")
    (repo / "initial.txt").write_text("initial\n")
    git_cmd("add", "-A")
    git_cmd("commit", "-qm", "base")
    base = git_cmd("rev-parse", "HEAD")
    import random
    import string

    token = "gh" + "p_" + "".join(random.Random(17).choices(string.ascii_letters + string.digits, k=36))
    (repo / "secret.txt").write_text(token + "\n")
    git_cmd("add", "-A")
    git_cmd("commit", "-qm", "head")
    marker = tmp_path / "marker"
    if hidden:
        secret_commit = git_cmd("rev-parse", "HEAD")
        (repo / "secret.txt").unlink()
        (repo / ".gitattributes").write_text("*.env -diff\n*.py filter=bad\n")
        (repo / ".gitleaksignore").write_text(f"{secret_commit}:secret.txt:github-pat:1\n")
        (repo / "hidden.env").write_text(
            "gh"
            + "p_"
            + "".join(random.Random(18).choices(string.ascii_letters + string.digits, k=36))
            + "\n"
        )
        (repo / "binary.dat").write_bytes(
            (
                "gh" + "p_" + "".join(random.Random(19).choices(string.ascii_letters + string.digits, k=36))
            ).encode()
            + b"\x00\x00"
        )
        (repo / "example.py").write_text("eval(value)\n")
        git_cmd("add", "-A")
        git_cmd("commit", "-qm", "hidden")
        main_branch = git_cmd("branch", "--show-current")
        git_cmd("checkout", "-qb", "side")
        (repo / "side.txt").write_text("side\n")
        git_cmd("add", "-A")
        git_cmd("commit", "-qm", "side")
        git_cmd("checkout", "-q", main_branch)
        (repo / "main.txt").write_text("main\n")
        git_cmd("add", "-A")
        git_cmd("commit", "-qm", "main")
        git_cmd("merge", "-q", "--no-commit", "side")
        merge_token = (
            "gh" + "p_" + "".join(random.Random(20).choices(string.ascii_letters + string.digits, k=36))
        )
        (repo / "merge.txt").write_text(merge_token + "\n")
        git_cmd("add", "-A")
        git_cmd("commit", "-qm", "merge")
        command = "touch " + str(marker)
        for key in ("core.fsmonitor", "core.pager", "filter.bad.clean", "filter.bad.smudge"):
            git_cmd("config", key, command)
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text("#!/bin/sh\n" + command + "\n")
        hook.chmod(0o755)
        git_cmd("config", "core.hooksPath", str(hooks))
    head = git_cmd("rev-parse", "HEAD")
    install = "scan-test-" + uuid4().hex
    docker = Docker(install)
    tools = ScanTools(gitleaks=Path(gitleaks), git=Path(git), semgrep_venv=semgrep.parents[1])
    try:
        checks = load_checks(Path("."))
        if wrong_version:
            checks = checks.model_copy(
                update={"gitleaks": checks.gitleaks.model_copy(update={"version": "wrong"})}
            )
        if timeout:
            checks = checks.model_copy(
                update={"gitleaks": checks.gitleaks.model_copy(update={"timeout": 0.001})}
            )
        receipt = run_scan(
            docker,
            repo,
            tools=tools,
            checks=checks,
            rules_dir=Path("config/scan"),
            base_sha=base,
            head_sha=head,
            install_id=install,
            owner="test",
        )
        if wrong_version:
            assert receipt.status == "blocked" and receipt.reason == "scanner_version"
        elif timeout:
            assert receipt.status == "blocked" and receipt.reason == "scanner_timeout"
        else:
            assert receipt.status == "done", receipt.reason
            assert any(f.tool == "gitleaks" and f.file == "secret.txt" for f in receipt.findings)
            if hidden:
                assert {"hidden.env", "binary.dat", "merge.txt"} <= {
                    f.file for f in receipt.findings if f.tool == "gitleaks"
                }
                assert any(f.tool == "semgrep" and f.file == "example.py" for f in receipt.findings)
                assert not marker.exists()
    finally:
        assert docker.owned("container") == ()
        assert docker.owned("volume") == ()


def test_docker_detects_new_secret_and_cleans_up(tmp_path: Path) -> None:
    _docker_scan(tmp_path)


def test_docker_wrong_version_is_blocked_and_cleans_up(tmp_path: Path) -> None:
    _docker_scan(tmp_path, wrong_version=True)


def test_docker_timeout_is_blocked_and_cleans_up(tmp_path: Path) -> None:
    _docker_scan(tmp_path, timeout=True)


def test_docker_scans_hidden_and_deleted_secrets_and_ignores_source_config(tmp_path: Path) -> None:
    _docker_scan(tmp_path, hidden=True)


def test_docker_cleans_up_after_exception(tmp_path: Path, monkeypatch) -> None:
    import pytest

    import aegisflow.quality.scan_run as scan_run

    def fail(*args, **kwargs):
        raise RuntimeError("test_failure")

    monkeypatch.setattr(scan_run, "scan", fail)
    with pytest.raises(RuntimeError, match="test_failure"):
        _docker_scan(tmp_path)
