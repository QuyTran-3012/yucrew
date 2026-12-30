import json
import os
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / ".claude/hooks/block-secrets-on-commit.sh"


def bash_path() -> str:
    if os.name == "nt":
        for root in ("C:/Program Files/Git", "C:/Program Files (x86)/Git"):
            candidate = Path(root) / "bin/bash.exe"
            if candidate.is_file():
                return str(candidate)
    found = shutil.which("bash")
    if found is None:
        pytest.fail("Bash is required")
    return found


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo with spaces"
    path.mkdir()
    git(path, "init")
    git(path, "config", "user.name", "Hook Test")
    git(path, "config", "user.email", "hook@example.invalid")
    (path / "clean.txt").write_text("clean\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-m", "initial")
    return path


def environment() -> dict[str, str]:
    env = os.environ.copy()
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return env


def git(repo: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], env=environment(), capture_output=True, check=False
    )
    succeeded = result.returncode == 0
    assert succeeded


def run_hook(repo: Path, command: str, *, env: dict[str, str] | None = None, raw: str | None = None):
    return subprocess.run(
        [bash_path(), str(HOOK)],
        input=raw if raw is not None else json.dumps({"cwd": str(repo), "tool_input": {"command": command}}),
        text=True,
        capture_output=True,
        env=environment() if env is None else env,
        check=False,
    )


def fake_secret() -> str:
    return "gh" + "p_" + secrets.token_hex(24)


def test_blocks_staged_secret(repo: Path):
    (repo / "config.txt").write_text(fake_secret(), encoding="utf-8")
    git(repo, "add", ".")
    result = run_hook(repo, "git commit -m test")
    assert result.returncode == 2
    assert "github-token config.txt:1" in result.stderr


def test_secret_redacted_everywhere(repo: Path):
    canary = fake_secret()
    name = canary + ".txt"
    (repo / name).write_text("prefix-" + canary + "-suffix\n", encoding="utf-8")
    (repo / ".env.local").write_text(canary, encoding="utf-8")
    git(repo, "add", ".")
    result = run_hook(repo, "git commit -m test")
    blocked = result.returncode == 2
    output = result.stdout + result.stderr
    redacted = all(part not in output for part in (canary, canary[3:19], "prefix-", "-suffix", ".env.local"))
    identified = "file#" in output
    assert blocked
    assert redacted
    assert identified


def test_allows_clean_commit(repo: Path):
    (repo / "clean.txt").write_text("updated\n", encoding="utf-8")
    git(repo, "add", ".")
    assert run_hook(repo, "git commit -m test").returncode == 0


def test_missing_jq_fails_closed(repo: Path, tmp_path: Path):
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("cat", "git", "grep", "mktemp", "readlink", "rm", "tr"):
        found = shutil.which(name)
        if found is None:
            candidate = Path(bash_path()).parent.parent / "usr/bin" / (name + ".exe")
            assert candidate.is_file()
            found = str(candidate)
        wrapper = tools / name
        wrapper.write_text(
            f'#!{Path(bash_path()).as_posix()}\nexec {shlex.quote(Path(found).as_posix())} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    env = environment()
    env["PATH"] = str(tools)
    result = run_hook(repo, "git commit -m test", env=env)
    assert result.returncode == 2
    assert "install jq" in result.stderr.lower()


@pytest.mark.parametrize(
    "form",
    ["path", "only", "include", "add", "config", "directory", "quoted", "newline", "all"],
)
def test_commit_bypasses(repo: Path, form: str):
    name = "with space.txt" if form == "quoted" else "secret.txt"
    if form == "newline":
        if os.name == "nt":
            # Git's index supports newline paths even on Windows filesystems that do not.
            name = "line\nbreak.txt"
            blob = subprocess.run(
                ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                input=fake_secret(),
                text=True,
                capture_output=True,
                env=environment(),
                check=False,
            )
            assert blob.returncode == 0
            git(repo, "update-index", "--add", "--cacheinfo", "100644", blob.stdout.strip(), name)
            result = run_hook(repo, "git commit -m test")
            assert result.returncode == 2
            return
        name = "line\nbreak.txt"
    (repo / name).write_text(fake_secret(), encoding="utf-8")
    if form in {"path", "only", "include", "all"}:
        (repo / name).write_text("original\n", encoding="utf-8")
        git(repo, "add", "--", name)
        git(repo, "commit", "-m", "track")
        (repo / name).write_text(fake_secret(), encoding="utf-8")
    commands = {
        "path": "git commit secret.txt -m test",
        "only": "git commit --only secret.txt -m test",
        "include": "git commit --include secret.txt -m test",
        "add": "git add secret.txt && git commit -m test",
        "config": "git -c core.quotePath=false commit -m test",
        "directory": f'git -C "{repo.as_posix()}" commit -m test',
        "quoted": 'git commit "with space.txt" -m test',
        "newline": "git commit -m test",
        "all": "git commit -am test",
    }
    if form in {"quoted", "newline"}:
        git(repo, "add", "--", name)
        (repo / name).write_text("clean now\n", encoding="utf-8")
    result = run_hook(repo.parent if form == "directory" else repo, commands[form])
    assert result.returncode == 2
    assert "\nbreak.txt" not in result.stderr


@pytest.mark.parametrize("contains_secret", [False, True])
def test_unborn_head(tmp_path: Path, contains_secret: bool):
    git(tmp_path, "init")
    (tmp_path / "first.txt").write_text(fake_secret() if contains_secret else "clean\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    assert run_hook(tmp_path, "git commit -m first").returncode == (2 if contains_secret else 0)


@pytest.mark.parametrize("raw", ["not json", "{} trailing", "{}\n{}"])
def test_invalid_json(repo: Path, raw: str):
    assert run_hook(repo, "", raw=raw).returncode == 2


def test_non_commit_command(repo: Path):
    (repo / "secret.txt").write_text(fake_secret(), encoding="utf-8")
    assert run_hook(repo, "git status").returncode == 0


def test_git_scan_failure(tmp_path: Path):
    assert run_hook(tmp_path, "git commit -m test").returncode == 2


def test_corrupt_index_fails_closed(repo: Path):
    (repo / ".git/index").write_bytes(b"broken index")
    assert run_hook(repo, "git commit -m test").returncode == 2


def test_directory_argument_whitespace(repo: Path):
    result = run_hook(repo.parent, f'git\t-C\t"{repo.as_posix()}" commit -m test')
    assert result.returncode == 0


def test_sanitized_path_cannot_expose_secret(repo: Path):
    canary = fake_secret()
    name = canary[:10] + "\n" + canary[10:] + ".txt"
    blob = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
        input=canary,
        text=True,
        capture_output=True,
        env=environment(),
        check=False,
    )
    assert blob.returncode == 0
    git(repo, "update-index", "--add", "--cacheinfo", "100644", blob.stdout.strip(), name)
    result = run_hook(repo, "git commit -m test")
    blocked = result.returncode == 2
    redacted = canary not in result.stdout + result.stderr
    assert blocked
    assert redacted


@pytest.mark.parametrize("sensitive", [".en" + "v", "google_accounts." + "json", "settings.local." + "json"])
def test_sensitive_names_redacted(repo: Path, sensitive: str):
    (repo / sensitive).write_text("clean\n", encoding="utf-8")
    git(repo, "add", ".")
    result = run_hook(repo, "git commit -m test")
    assert result.returncode == 2
    assert "sensitive-name file#" in result.stderr
    assert sensitive not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "parts",
    [
        ("sk", "-ant-", "a" * 24),
        ("ANTHROPIC_AUTH_", "TOKEN=", "a" * 24),
        ('"private_', 'key":', '"dummy"'),
        ("BEGIN RSA ", "PRIVATE ", "KEY"),
        ("AI", "za", "a" * 35),
    ],
)
def test_source_patterns(repo: Path, parts: tuple[str, ...]):
    (repo / "sample.txt").write_text("safe\n" + "".join(parts), encoding="utf-8")
    git(repo, "add", ".")
    result = run_hook(repo, "git commit -m test")
    blocked = result.returncode == 2
    located = "sample.txt:2" in result.stderr
    redacted = "".join(parts) not in result.stdout + result.stderr
    assert blocked
    assert located
    assert redacted


@pytest.mark.parametrize(
    "form",
    [
        "cd",
        "cd-quoted",
        "pushd",
        "absolute-git",
        "subshell",
        "substitution",
        "bash",
        "group",
        "git-dirs-equals",
        "git-dirs-spaces",
        "git-exe",
    ],
)
@pytest.mark.parametrize("contains_secret", [False, True])
def test_command_forms_block(repo: Path, form: str, contains_secret: bool):
    (repo / "secret.txt").write_text(fake_secret() if contains_secret else "clean\n", encoding="utf-8")
    git(repo, "add", ".")
    # An unquoted path also needs its own directory without spaces.
    simple = repo.parent / "simple"
    git(repo, "clone", "--no-local", str(repo), str(simple))
    (simple / "secret.txt").write_text(fake_secret() if contains_secret else "clean\n", encoding="utf-8")
    git(simple, "add", ".")
    quoted = shlex.quote(repo.as_posix())
    forms = {
        "cd": f"cd {simple.as_posix()} && git commit -m x",
        "cd-quoted": f"cd {quoted} && git commit -m x",
        "pushd": f"pushd {quoted} && git commit -m x",
        "absolute-git": "/usr/bin/git commit -m x",
        "subshell": "(git commit -m x)",
        "substitution": "x=$(git commit -m x)",
        "bash": "bash -c 'git commit -m x'",
        "group": "{ git commit; }",
        "git-dirs-equals": f"git --git-dir={quoted}/.git --work-tree={quoted} commit",
        "git-dirs-spaces": f"git --git-dir {quoted}/.git --work-tree {quoted} commit",
        "git-exe": "C:/Program\\ Files/Git/bin/git.exe commit -m x",
    }
    elsewhere = form in {"cd", "cd-quoted", "pushd", "git-dirs-equals", "git-dirs-spaces"}
    assert run_hook(repo.parent if elsewhere else repo, forms[form]).returncode == (
        2 if contains_secret else 0
    )


@pytest.mark.parametrize("flag", ["-f", "--force", "-Af", "-fa"])
def test_force_add_requires_separate_command(repo: Path, flag: str):
    (repo / ".gitignore").write_text("ignored-secret.txt\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "ignore")
    (repo / "ignored-secret.txt").write_text(fake_secret(), encoding="utf-8")
    result = run_hook(repo, f"git add {flag} ignored-secret.txt && git commit")
    assert result.returncode == 2
    assert "run git add separately first" in result.stderr
    git(repo, "add", "-f", "ignored-secret.txt")
    assert run_hook(repo, "git commit").returncode == 2


@pytest.mark.parametrize(
    "command",
    ["grep -C 3 foo a; git commit -m x", "tar -C /tmp ...; git commit", "git commit -m 'use -C flag'"],
)
def test_unrelated_directory_options_are_clean(repo: Path, command: str):
    assert run_hook(repo, command).returncode == 0


@pytest.mark.parametrize("has_secret", [False, True])
def test_env_example_content_is_scanned(repo: Path, has_secret: bool):
    (repo / ".env.example").write_text(
        fake_secret() if has_secret else "API_KEY\nMODEL_NAME\n", encoding="utf-8"
    )
    git(repo, "add", ".env.example")
    assert run_hook(repo, "git commit").returncode == (2 if has_secret else 0)


@pytest.mark.parametrize("state", ["untracked", "modified"])
@pytest.mark.parametrize("secret_target", [False, True])
def test_symlink_target_text(repo: Path, state: str, secret_target: bool):
    git(repo, "config", "core.symlinks", "true")
    link = repo / "link.txt"
    if state == "modified":
        # Seed the index portably; symlinks need Developer Mode or privilege on Windows.
        blob = subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
            input="old-target",
            text=True,
            capture_output=True,
            env=environment(),
            check=False,
        )
        assert blob.returncode == 0
        git(repo, "update-index", "--add", "--cacheinfo", "120000", blob.stdout.strip(), "link.txt")
        git(repo, "commit", "-m", "link")
    target = fake_secret() if secret_target else "target.txt"
    (repo / "target.txt").write_text(fake_secret(), encoding="utf-8")
    (repo / ".gitignore").write_text("target.txt\n", encoding="utf-8")
    link.symlink_to(target)
    result = run_hook(repo, "git commit")
    assert result.returncode == (2 if secret_target else 0)


@pytest.mark.parametrize("argument", ["$REPO", "`pwd`", "~someone/repo", "repo*", "repo?", "repo[12]"])
@pytest.mark.parametrize("prefix", ["cd", "pushd", "git -C", "git --git-dir", "git --work-tree"])
def test_unexpanded_paths_require_literal(repo: Path, prefix: str, argument: str):
    result = run_hook(repo, f'{prefix} "{argument}"; git commit')
    assert result.returncode == 2
    assert "use a literal path" in result.stderr


@pytest.mark.parametrize("prefix", ["cd", "pushd", "git -C", "git --work-tree", "git --git-dir"])
def test_literal_home_paths(repo: Path, prefix: str):
    env = environment()
    env["HOME"] = repo.parent.as_posix()
    argument = "~/" + repo.name
    result = run_hook(repo.parent, f'{prefix} "{argument}"; git commit', env=env)
    assert result.returncode == 0


def test_large_text_last_line(repo: Path):
    (repo / "lockfile.txt").write_text("dependency=1\n" * 14_999 + fake_secret() + "\n", encoding="utf-8")
    git(repo, "add", ".")
    result = run_hook(repo, "git commit")
    assert result.returncode == 2
    assert "github-token lockfile.txt:15000" in result.stderr


@pytest.mark.parametrize("home", ["~/", "$HOME/", "${HOME}/"])
def test_home_path_without_quotes(repo: Path, home: str):
    env = environment()
    env["HOME"] = repo.parent.as_posix()
    command = f"cd {home}{shlex.quote(repo.name)} && git commit"
    allowed = run_hook(repo.parent, command, env=env).returncode == 0
    assert allowed


@pytest.mark.parametrize("status", [2, 127])
def test_grep_failure_blocks(repo: Path, tmp_path: Path, status: int):
    tools = tmp_path / "tools"
    tools.mkdir()
    wrapper = tools / "grep"
    wrapper.write_text(f"exit {status}\n", encoding="utf-8")
    wrapper.chmod(0o755)
    env = environment()
    env["PATH"] = str(tools) + os.pathsep + env["PATH"]
    (repo / "changed.txt").write_text("clean\n", encoding="utf-8")
    result = run_hook(repo, "git commit", env=env)
    assert result.returncode == 2
    assert "grep-scan-error" in result.stderr


@pytest.mark.parametrize("prefix", ["cd --", "cd -P", "pushd --", "pushd -n"])
@pytest.mark.parametrize("contains_secret", [False, True])
def test_directory_builtin_options(repo: Path, prefix: str, contains_secret: bool):
    (repo / "changed.txt").write_text(fake_secret() if contains_secret else "clean\n", encoding="utf-8")
    git(repo, "add", ".")
    command = f"{prefix} {shlex.quote(repo.as_posix())} && git commit"
    assert run_hook(repo.parent, command).returncode == (2 if contains_secret else 0)


@pytest.mark.parametrize("contains_secret", [False, True])
def test_relative_previous_candidate(repo: Path, contains_secret: bool):
    (repo / "changed.txt").write_text(fake_secret() if contains_secret else "clean\n", encoding="utf-8")
    git(repo, "add", ".")
    command = f"cd {shlex.quote(repo.parent.name)} && cd {shlex.quote(repo.name)} && git commit"
    assert run_hook(repo.parent.parent, command).returncode == (2 if contains_secret else 0)


def test_binary_content_is_scanned(repo: Path):
    (repo / "sample.bin").write_bytes(b"\x00" * (2 * 1024 * 1024) + b"\n" + fake_secret().encode())
    git(repo, "add", ".")
    result = run_hook(repo, "git commit")
    assert result.returncode == 2
    assert "github-token sample.bin:2" in result.stderr
