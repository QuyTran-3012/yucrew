import os
import random
import shutil
import string
import subprocess
from pathlib import Path

import pytest

from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.security import RangeFacts, ScanPaths, ToolRun, read_range, scan


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (ToolRun(exit_code=None, stdout=b"", report=None, timed_out=False), "scanner_missing"),
        (ToolRun(exit_code=0, stdout=b"", report=None, timed_out=True), "scanner_timeout"),
        (ToolRun(exit_code=0, stdout=b"wrong", report=None, timed_out=False), "scanner_version"),
    ],
)
def test_version_failures(result: ToolRun, reason: str) -> None:
    checks = load_checks(Path("."))
    receipt = scan(
        lambda argv, timeout: result,
        checks=checks,
        paths=ScanPaths(git_dir="/clone", tree="/workspace", rules="/rules", report="/report"),
        base_sha="a" * 40,
        head_sha="b" * 40,
        facts=RangeFacts(commits=1, adding=1),
    )
    assert receipt.status == "blocked"
    assert receipt.reason == reason


@pytest.mark.parametrize(
    ("commits", "git_result", "reason"),
    [
        (0, ToolRun(exit_code=0, stdout=b"0 commits scanned", report=b"[]", timed_out=False), "empty_range"),
        (
            1,
            ToolRun(exit_code=0, stdout=b"0 commits scanned", report=b"[]", timed_out=False),
            "range_mismatch",
        ),
        (
            1,
            ToolRun(exit_code=7, stdout=b"1 commits scanned", report=b"[]", timed_out=False),
            "report_invalid",
        ),
        (
            1,
            ToolRun(exit_code=0, stdout=b"1 commits scanned", report=b"broken", timed_out=False),
            "report_invalid",
        ),
        (1, ToolRun(exit_code=2, stdout=b"", report=None, timed_out=False), "scanner_failed"),
    ],
)
def test_scan_rejects_bad_results(commits: int, git_result: ToolRun, reason: str) -> None:
    checks = load_checks(Path("."))
    sarif = (
        b'{"version":"2.1.0","runs":[{"tool":{"driver":{"name":"semgrep"}},'
        b'"results":[{"ruleId":"r","locations":[{"physicalLocation":'
        b'{"artifactLocation":{"uri":"a.py"},"region":{"startLine":1}}}]}]}]}'
    )

    def run(argv: tuple[str, ...], timeout: float) -> ToolRun:
        if argv[1] in ("version", "--version"):
            version = checks.gitleaks.version if argv[0] == "gitleaks" else checks.semgrep.version
            return ToolRun(exit_code=0, stdout=version.encode(), report=None, timed_out=False)
        if argv[0] == "gitleaks":
            return git_result
        return ToolRun(exit_code=0, stdout=b"", report=sarif, timed_out=False)

    receipt = scan(
        run,
        checks=checks,
        paths=ScanPaths(git_dir="/clone", tree="/workspace", rules="/rules", report="/report"),
        base_sha="a" * 40,
        head_sha="b" * 40,
        facts=RangeFacts(commits=commits, adding=commits),
    )
    assert receipt.status == "blocked"
    assert receipt.reason == reason
    assert len(receipt.findings) == 1
    assert receipt.findings[0].tool == "semgrep"


GITLEAKS = Path.home() / ".local/bin/gitleaks"
SEMGREP = os.environ.get("YUCREW_TEST_SEMGREP", "")
ENV = {
    **os.environ,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "PATH": f"{Path(SEMGREP).parent}:{os.environ['PATH']}",
}
needs_gitleaks = pytest.mark.skipif(not GITLEAKS.is_file(), reason="gitleaks is not installed")
needs_semgrep = pytest.mark.skipif(not Path(SEMGREP).is_file(), reason="YUCREW_TEST_SEMGREP is not set")


def token(seed: int) -> str:
    return "gh" + "p_" + "".join(random.Random(seed).choices(string.ascii_letters + string.digits, k=36))


class Repo:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.base = self.commit({"initial.txt": "initial\n"})

    def git(self, *args: str) -> str:
        identity = (
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
        )
        command = ("git", *identity, "-C", str(self.root), *args)
        return subprocess.run(command, env=ENV, timeout=10, check=True, capture_output=True, text=True).stdout

    def commit(self, files: dict[str, str]) -> str:
        for name, content in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(content, encoding="utf-8")
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()


def real_scan(repo: Repo, tmp_path: Path, *, gitleaks: bool = True, semgrep: bool = False):
    tree = tmp_path / "tree"
    shutil.copytree(repo.root, tree, ignore=shutil.ignore_patterns(".git"))
    report = tmp_path / "report"
    checks = load_checks(Path("."))
    enabled = {"gitleaks": (gitleaks, GITLEAKS), "semgrep": (semgrep, SEMGREP)}

    def run(argv: tuple[str, ...], timeout: float) -> ToolRun:
        use, binary = enabled[argv[0]]
        if not use:
            if argv[1] in ("version", "--version"):
                version = getattr(checks, argv[0]).version
                return ToolRun(exit_code=0, stdout=version.encode(), report=None, timed_out=False)
            empty = b'{"version":"2.1.0","runs":[]}'
            return ToolRun(exit_code=0, stdout=b"", report=empty, timed_out=False)
        report.unlink(missing_ok=True)
        done = subprocess.run(
            (str(binary), *argv[1:]),
            env=ENV,
            timeout=timeout,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if argv[0] == "gitleaks" else subprocess.DEVNULL,
        )
        data = report.read_bytes() if report.exists() else None
        if data is not None:  # trong container cây nguồn nằm ở /workspace
            data = data.replace(str(tree).encode(), b"/workspace")
        return ToolRun(exit_code=done.returncode, stdout=done.stdout, report=data, timed_out=False)

    rules = str(Path("config/scan").resolve())
    head = repo.head()
    return scan(
        run,
        checks=checks,
        paths=ScanPaths(git_dir=str(repo.root / ".git"), tree=str(tree), rules=rules, report=str(report)),
        base_sha=repo.base,
        head_sha=head,
        facts=read_range(repo.root, repo.base, head),
    )


def test_read_range_rejects_what_is_not_a_descendant(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.git("checkout", "-q", "-b", "other")
    other = repo.commit({"other.txt": "other\n"})
    repo.git("checkout", "-q", "main")
    head = repo.commit({"main.txt": "main\n"})
    assert read_range(repo.root, repo.base, head).commits == 1
    for base, tip in ((other, head), ("a" * 40, head), ("--output=x", head)):
        with pytest.raises(ReportRejected, match="range"):
            read_range(repo.root, base, tip)


def deleted(repo: Repo) -> None:
    repo.commit({"secret.txt": token(1)})
    (repo.root / "secret.txt").unlink()
    repo.commit({})


def renamed(repo: Repo) -> None:
    repo.git("mv", "initial.txt", "renamed.txt")
    repo.commit({"renamed.txt": f"initial\nK={token(1)}\n"})


def own_rules(repo: Repo) -> None:
    allow_all = "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['.*']\n"
    repo.commit({".gitleaks.toml": allow_all, "a.txt": f"K={token(1)} # gitleaks:allow\n"})
    repo.commit({".gitleaksignore": f"{repo.head()}:a.txt:github-pat:1\n"})


def attributes(repo: Repo) -> None:
    repo.commit({".gitattributes": "*.env -diff\n", "a.env": f"K={token(1)}\n"})


def binary(repo: Repo) -> None:
    repo.commit({"a.dat": f"K={token(1)}\n\0\0"})


def merge_only(repo: Repo) -> None:
    repo.git("checkout", "-q", "-b", "side")
    repo.commit({"side.txt": "side\n"})
    repo.git("checkout", "-q", "main")
    repo.commit({"main.txt": "main\n"})
    repo.git("merge", "-q", "--no-commit", "side")
    repo.commit({"merged.txt": f"K={token(1)}\n"})


@needs_gitleaks
@pytest.mark.parametrize("hide", [deleted, renamed, own_rules, attributes, binary, merge_only])
def test_repository_cannot_hide_a_secret(tmp_path: Path, hide) -> None:
    repo = Repo(tmp_path / "repo")
    hide(repo)
    receipt = real_scan(repo, tmp_path)
    assert (receipt.status, receipt.reason) == ("done", None)
    assert receipt.findings and all(finding.tool == "gitleaks" for finding in receipt.findings)
    assert token(1) not in receipt.model_dump_json() + repr(receipt)


@needs_gitleaks
def test_range_without_new_lines_is_clean_not_blocked(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    repo.git("mv", "initial.txt", "renamed.txt")
    repo.commit({})
    receipt = real_scan(repo, tmp_path)
    assert (receipt.status, receipt.findings) == ("done", ())


HITS = {
    "eval.py": "eval(value)\n",
    "exec.py": "exec(value)\n",
    "shell.py": "import subprocess\nsubprocess.run(value, shell=True)\n",
    "system.py": "import os\nos.system(value)\n",
    "tls.py": "import requests\nrequests.get(url, verify=False)\n",
    "context.py": "import ssl\nssl._create_unverified_context()\n",
    "load.py": "import yaml\nyaml.load(value)\n",
    "sql.py": 'cursor.execute(f"select {value}")\n',
    "child.ts": 'import cp from "child_process";\ncp.exec(value);\n',
    "named.ts": 'import { exec } from "child_process";\nexec(value);\n',
    "html.tsx": "export const A = () => <div dangerouslySetInnerHTML={{ __html: value }} />;\n",
    "tls.ts": "const agent = new https.Agent({ rejectUnauthorized: false });\n",
}
CLEAN = {
    "ok/eval.py": "import ast\nast.literal_eval(value)\n",
    "ok/shell.py": 'import subprocess\nsubprocess.run(["ls"], shell=False)\n',
    "ok/tls.py": "import requests\nrequests.get(url, timeout=3)\n",
    "ok/load.py": "import yaml\nyaml.load(value, Loader=yaml.SafeLoader)\nyaml.safe_load(value)\n",
    "ok/sql.py": 'cursor.execute("select %s", (value,))\n',
    "ok/child.ts": 'import cp from "child_process";\ncp.exec("ls");\nconst m = /a/.exec(value);\n',
    "ok/html.tsx": "export const A = () => <div>{value}</div>;\n",
    "ok/tls.ts": "const agent = new https.Agent({ rejectUnauthorized: true });\n",
}


@needs_semgrep
def test_own_rules_hit_what_they_name_and_nothing_else(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "repo")
    nosem = {"nosem.py": "eval(value)  # nosemgrep\n", ".semgrepignore": "*\n", ".gitignore": "*\n"}
    large = {"large.py": "# " + "x" * 1_500_000 + "\neval(value)\n"}
    repo.commit(HITS | CLEAN | nosem | large)
    receipt = real_scan(repo, tmp_path, gitleaks=False, semgrep=True)
    assert receipt.reason == "range_mismatch"  # gitleaks giả không đếm commit
    assert {finding.file for finding in receipt.findings} == HITS.keys() | {"nosem.py", "large.py"}
