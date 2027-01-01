"""Check Library dùng cùng cấu hình và không nhận code dự án làm lệnh."""

import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.contracts.library import LibraryCheck, LibraryReference, LibraryScope
from aegisflow.library.checks import CheckLimits, LibraryReport, _compare, _validate, run_library_checks
from aegisflow.library.configuration import PROFILES, canonical, config_digest, copy_tools, sha
from aegisflow.library.resolver import AvailableTemplate, Resolution, ResolvedItem
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant


def test_empty_resolution_needs_no_tools(tmp_path):
    resolution = Resolution(items=(), omitted=(), available_templates=(), parts=(), total_tokens=0)
    report = run_library_checks(
        Docker("library-empty"),
        tmp_path,
        base_sha="a" * 40,
        head_sha="b" * 40,
        resolution=resolution,
        tools_dir=None,
        grant=Grant(
            install_id="library-empty",
            attempt_id="empty",
            request_id="empty",
            generation=0,
            policy_epoch=0,
            writable=False,
        ),
        stop=lambda: False,
    )
    assert isinstance(report, LibraryReport)
    assert report.checks == ()


def test_configuration_digest_tracks_rules(monkeypatch):
    from aegisflow.library import configuration

    before = config_digest("eslint")
    monkeypatch.setitem(configuration.RULES, "typescript-check-initialized-binding", {})
    assert config_digest("eslint") != before


ROOT = Path(__file__).resolve().parents[3]
BAD = "// before\n{ console.log(value); const value = 1; }\n// after\n"


def git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo,
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CEILING_DIRECTORIES": str(repo.parent),
            "GIT_TERMINAL_PROMPT": "0",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )
    return result.stdout.decode().strip()


def commits(tmp_path, before, after):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    shas = []
    for files in (before, after):
        for path in repo.rglob("*"):
            if ".git" not in path.parts and (path.is_file() or path.is_symlink()):
                path.unlink()
        for name, content in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.symlink_to("/outside/absent")
            elif isinstance(content, tuple):
                path.write_text(content[0])
                path.chmod(content[1])
            else:
                path.write_text(content)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "fixture", "--allow-empty")
        shas.append(git(repo, "rev-parse", "HEAD"))
    return repo, shas


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    directory = tmp_path_factory.mktemp("library-tools")
    # Dùng cache cục bộ giống A3, không cài gói hay liên hệ mạng.
    _, digest = copy_tools(
        ROOT / "web/node_modules",
        directory / "node_modules",
        PROFILES["typescript"],
    )
    tag = "aegisflow-sandbox:" + sha((ROOT / "deploy/runtime/checks.Dockerfile").read_bytes())
    image = (
        Docker("library-image-read")
        .run("image", "inspect", "--format", "{{.Id}}", tag)
        .stdout.decode()
        .strip()
    )
    return directory, digest, image


@pytest.fixture
def docker():
    client = Docker("library-c19-" + uuid4().hex)
    yield client
    assert client.owned("container") == client.owned("volume") == client.owned("network") == ()


def resolution(installed, other_scope=False, **updates):
    tools, digest, image = installed
    data = json.loads((ROOT / "library/stacks/typescript/checks.json").read_text())[0]
    data.update(
        tool_digest=digest,
        image_digest=image.removeprefix("sha256:"),
        config_digest=config_digest("eslint"),
        baseline_allowed=True,
    )
    data.update(updates)
    check = LibraryCheck.model_validate(data)
    item = ResolvedItem(
        reference=LibraryReference(
            release_digest="a" * 64, item_id=check.id, item_digest="b" * 64, kind="check"
        ),
        kind="check",
        scopes=(
            LibraryScope(
                path="app", stack_id="nodejs" if check.tool == "node" else "typescript", versions={}
            ),
        ),
        text=check.model_dump_json(),
        tokens=1,
        mode=check.mode,
    )
    return Resolution(
        items=(item,),
        omitted=(),
        available_templates=(
            AvailableTemplate(
                id="other",
                kind="component",
                path_pattern="app/other/component.ts",
                scopes=(LibraryScope(path="app/other", stack_id="vue", versions={}),),
            ),
        )
        if other_scope
        else (),
        parts=(),
        total_tokens=1,
    )


def run(
    docker, tmp_path, installed, before, after, *, stop=lambda: False, limits=None, tools=True, **updates
):
    repo, (base, head) = commits(tmp_path, before, after)
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id="test",
        generation=0,
        policy_epoch=0,
        writable=False,
    )
    return run_library_checks(
        docker,
        repo,
        base_sha=base,
        head_sha=head,
        resolution=resolution(installed, **updates),
        tools_dir=installed[0] if tools else None,
        grant=grant,
        stop=stop,
        limits=limits,
    ).checks[0]


@pytest.mark.parametrize(
    "before,after,state,new",
    [
        ({}, {"app/a.ts": BAD}, "failed", (True,)),
        ({}, {"app/a.tsx": "const el = <div>{value}</div>; const value = 1;"}, "failed", (True,)),
        ({"app/a.ts": BAD}, {"app/a.ts": BAD}, "passed", (False,)),
        ({"app/a.ts": BAD}, {"app/a.ts": "\n\n" + BAD}, "passed", (False,)),
        ({"app/a.ts": BAD}, {"app/a.ts": BAD + BAD}, "failed", (False, True)),
        ({"app/a.ts": BAD}, {"app/b.ts": BAD}, "passed", (False,)),
        ({"app/a.ts": BAD}, {}, "passed", ()),
    ],
)
def test_docker_baselines(docker, tmp_path, installed, before, after, state, new):
    result = run(docker, tmp_path, installed, before, after)
    assert result.state == state
    assert tuple(f.new for f in result.findings) == new


def test_docker_hostile_config_inline_symlink_option_and_other_stack(docker, tmp_path, installed):
    hostile = "require('node:fs').writeFileSync('/build/pwned','x'); throw Error();"
    files = {
        "app/--fix.ts": "/* eslint-disable */\n" + BAD,
        "app/eslint.config.js": hostile,
        "app/plugin.js": hostile,
        "app/node_modules/plugin/index.js": hostile,
        "app/link.ts": None,
        "elsewhere/a.ts": BAD,
        "app/package.json": '{"type":"module","scripts":{"pretest":"bad"}}',
    }
    result = run(docker, tmp_path, installed, {}, files)
    assert result.state == "failed"
    assert [(f.path, f.rule_id) for f in result.findings] == [("app/--fix.ts", "no-use-before-define")]


def test_docker_old_fault_touched_without_baseline(docker, tmp_path, installed):
    result = run(
        docker, tmp_path, installed, {"app/a.ts": BAD}, {"app/a.ts": "\n" + BAD}, baseline_allowed=False
    )
    assert result.state == "failed" and not result.findings[0].new


@pytest.mark.parametrize(
    "updates,tools,state",
    [
        ({}, False, "tool_missing"),
        ({"tool_digest": "c" * 64}, True, "tool_changed"),
        ({"config_digest": "c" * 64}, True, "tool_changed"),
        ({"tool": "typescript", "argv": ["tsc", "--noEmit"]}, True, "sample_only"),
        ({"image_digest": "c" * 64}, True, "tool_missing"),
    ],
)
def test_closed_tool_states(docker, tmp_path, installed, updates, tools, state):
    assert run(docker, tmp_path, installed, {}, {}, tools=tools, **updates).state == state


@pytest.mark.parametrize("limits", [CheckLimits(max_files=0), CheckLimits(max_bytes=1)])
def test_file_limit_closes_without_partial_result(docker, tmp_path, installed, limits):
    assert run(docker, tmp_path, installed, {}, {"app/a.ts": BAD}, limits=limits).state == "report_invalid"


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b"[]",
        b"{",
        canonical({"nonce": "wrong", "diagnostics": []}),
        canonical({"nonce": "n", "diagnostics": [{"rule_id": "x", "path": "absent", "line": 1}]}),
        canonical({"nonce": "n", "diagnostics": [{"rule_id": "x", "path": "a", "line": True}]}),
    ],
)
def test_forged_and_malformed_reports(body):
    with pytest.raises(ValueError):
        _validate(body, "n", {"a": b"x"})


def test_report_cap_counts_all_findings():
    head = {f"{i}.js": b"x" for i in range(205)}
    rows = [{"rule_id": "rule", "path": p, "line": 1} for p in head]
    findings, failed, omitted = _compare(dict(list(head.items())[:200]), head, rows[:200], rows, True)
    assert failed and len(findings) == 200 and omitted == 5
    assert [f.new for f in findings] == [True] * 5 + [False] * 195


def test_docker_stop_during_check(docker, tmp_path, installed, monkeypatch):
    from aegisflow.library import checks

    original = checks.PROJECT
    monkeypatch.setattr(
        checks,
        "PROJECT",
        original.replace(
            "const request=JSON.parse(fs.readFileSync('/build/private/request.json','utf8'));",
            "fs.writeFileSync('/build/started','1');while(true){};",
        ),
    )
    triggered = []

    def stop():
        for container in docker.owned("container", role="sandbox"):
            probe = docker.run(
                "exec",
                container,
                "python",
                "-I",
                "-c",
                "from pathlib import Path;print(Path('/build/started').is_file())",
                check=False,
            )
            if probe.returncode == 0 and probe.stdout.strip() == b"True":
                triggered.append(time.monotonic())
                return True
        return False

    result = run(docker, tmp_path, installed, {}, {"app/a.ts": BAD}, stop=stop, timeout_s=60)
    assert result.state == "timeout" and triggered
    # Gồm cả thời gian Docker dọn hộp; không ngắt được thì phải chờ hết 60 giây.
    assert time.monotonic() - triggered[0] < 10


@pytest.mark.parametrize(
    "replacement,state",
    [
        ("while(true){};", "timeout"),
        ("const a=[];while(true)a.push(Buffer.alloc(1024*1024,1));", "oom"),
        ("process.exit(0);", "report_invalid"),
    ],
)
def test_docker_closed_execution_states(docker, tmp_path, installed, monkeypatch, replacement, state):
    from aegisflow.library import checks

    monkeypatch.setattr(
        checks,
        "PROJECT",
        checks.PROJECT.replace(
            "const request=JSON.parse(fs.readFileSync('/build/private/request.json','utf8'));", replacement
        ),
    )
    assert run(docker, tmp_path, installed, {}, {"app/a.ts": BAD}, timeout_s=1, memory_mb=96).state == state


def test_settings_tools_absolute_and_empty(tmp_path):
    from aegisflow.settings import Settings

    values = {
        "YUCREW_DATABASE_URL": "postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test",
        "YUCREW_DATA_DIR": str(tmp_path),
    }
    assert Settings.from_env({**values, "YUCREW_LIBRARY_TOOLS": ""}).library_tools is None
    assert Settings.from_env({**values, "YUCREW_LIBRARY_TOOLS": str(tmp_path)}).library_tools == tmp_path
    with pytest.raises(ValueError):
        Settings.from_env({**values, "YUCREW_LIBRARY_TOOLS": "relative"})


def test_docker_exception_cleans_resources(docker, tmp_path, installed, monkeypatch):
    from aegisflow.library.checks import Sandbox

    def broken(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(Sandbox, "run", broken)
    with pytest.raises(RuntimeError, match="injected"):
        run(docker, tmp_path, installed, {}, {"app/a.ts": BAD})


def test_docker_node_check_does_not_execute_source(docker, tmp_path, installed):
    directory, _, image = installed
    node_install = (directory, sha(b""), image)
    result = run(
        docker,
        tmp_path,
        node_install,
        {},
        {
            "app/a.cjs": "const = ;",
            "app/valid.cjs": "throw Error('execution-forbidden');",
            "app/typed.ts": "export enum Kind { A }",
            "app/module.js": "import fs from 'node:fs';\nexport const x = await fs;\n",
            "app/broken.js": "export const ok = 1;\nexport const = ;\n",
            "app/script.js": "module.exports = 1; return;",
        },
        tool="node",
        argv=["node", "--check"],
        config_digest=config_digest("node-check"),
    )
    assert result.state == "failed"
    assert [(f.path, f.rule_id, f.line) for f in result.findings] == [
        ("app/a.cjs", "node-syntax", 1),
        ("app/broken.js", "node-syntax", 2),
    ]


def test_docker_sample_digest_changes_with_shared_rules(docker, tmp_path, monkeypatch, installed):
    import importlib.util

    from aegisflow.library import configuration

    spec = importlib.util.spec_from_file_location("sample_c19", ROOT / "tools/library/sample_runner.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    before = module.execute(
        docker, tmp_path, "typescript", {"a.ts": BAD}, "a.ts", "eslint", "no-use-before-define"
    )
    assert before["accepted"]
    assert before["tool_digest"] == installed[1]
    monkeypatch.setitem(configuration.RULES, "typescript-check-initialized-binding", {})
    after = module.execute(
        docker, tmp_path, "typescript", {"a.ts": BAD}, "a.ts", "eslint", "no-use-before-define"
    )
    assert not after["accepted"]
    assert before["config_digest"] != after["config_digest"] == config_digest("eslint")


def test_docker_stop_during_import(docker, tmp_path, installed):
    triggered = []

    def stop():
        if docker.owned("container", role="tree-helper"):
            if not triggered:
                triggered.append(time.monotonic())
            return True
        return False

    result = run(docker, tmp_path, installed, {}, {"app/a.ts": BAD}, stop=stop)
    assert result.state == "timeout" and triggered
    assert time.monotonic() - triggered[0] < 10  # xa hạn của lượt kiểm, đủ cho Docker lúc máy bận


def test_docker_nested_other_stack_is_not_judged(docker, tmp_path, installed):
    result = run(
        docker,
        tmp_path,
        installed,
        {},
        {"app/good.ts": "const n = 1;", "app/other/a.ts": BAD},
        other_scope=True,
    )
    assert result.state == "passed" and result.findings == ()


def test_docker_old_fault_in_mode_changed_file_counts(docker, tmp_path, installed):
    result = run(
        docker, tmp_path, installed, {"app/a.ts": BAD}, {"app/a.ts": (BAD, 0o755)}, baseline_allowed=False
    )
    assert result.state == "failed" and not result.findings[0].new


def test_docker_l14_forbidden_baseline_counts_untouched_fault(docker, tmp_path, installed):
    result = run(
        docker,
        tmp_path,
        installed,
        {"app/a.ts": BAD},
        {"app/a.ts": BAD, "app/added.ts": "export const n = 1;"},
        baseline_allowed=False,
    )
    assert result.state == "failed" and not result.findings[0].new


@pytest.mark.parametrize("node", [False, True])
def test_docker_eof_diagnostic_keeps_real_line(docker, tmp_path, installed, node):
    updates = {}
    if node:
        installed = (installed[0], sha(b""), installed[2])
        updates = {"tool": "node", "argv": ["node", "--check"], "config_digest": config_digest("node-check")}
    path = "app/a.cjs" if node else "app/a.ts"
    result = run(docker, tmp_path, installed, {}, {path: "const n = (\n"}, **updates)
    assert result.state == "failed"
    assert [(f.path, f.line) for f in result.findings] == [(path, 2 if node else 1)]
