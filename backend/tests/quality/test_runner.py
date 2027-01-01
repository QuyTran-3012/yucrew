import hashlib
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.entities import Scope
from aegisflow.quality.junit import read_junit
from aegisflow.quality.runner import Cancelled, _one, classify, run_checks
from aegisflow.quality.scripts import CheckScript, Need, load_scripts
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, ensure_image

ROOT = Path(__file__).resolve().parents[3]
PASS_XML = b'<testsuite><testcase classname="fixture" name="a"/></testsuite>'
FAIL_XML = PASS_XML.replace(b"/>", b"><failure/></testcase>", 1)
SKIP_XML = PASS_XML.replace(b"/>", b"><skipped/></testcase>", 1)


@pytest.fixture(autouse=True)
def temporary_checkouts_are_removed(monkeypatch):
    from aegisflow.quality import runner

    paths = []

    def create(**kwargs):
        directory = tempfile.TemporaryDirectory(**kwargs)
        paths.append(Path(directory.name))
        return directory

    monkeypatch.setattr(runner, "tempfile", SimpleNamespace(TemporaryDirectory=create))
    yield
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize(
    "exit_code,timed_out,oom,xml,expected",
    [
        (0, False, False, PASS_XML, None),
        (1, False, False, FAIL_XML, "tests_failed"),
        (0, False, False, FAIL_XML, "exit_mismatch"),
        (1, False, False, PASS_XML, "exit_mismatch"),
        (0, False, False, b"<testsuite/>", "no_cases"),
        (0, False, False, SKIP_XML, "no_cases"),
        (None, True, False, PASS_XML, "timeout"),
        (137, False, False, PASS_XML, "oom"),
        (0, False, True, PASS_XML, "oom"),
        (-9, False, False, PASS_XML, "killed"),
        (143, False, False, PASS_XML, "killed"),
    ],
)
def test_outcome_table(exit_code, timed_out, oom, xml, expected):
    output = ToolOutput(exit_code, "", "", timed_out, False)
    assert classify(output, read_junit(xml, "unit").to_verify(), None, oom) == expected


@pytest.mark.parametrize("oom_kills,expected", [(0, "exit_mismatch"), (1, "oom")])
def test_one_keeps_cases_in_receipt(monkeypatch, oom_kills, expected):
    from aegisflow.quality import runner

    class Box:
        container = "box"

        def run(self, argv, timeout, env=None):
            return ToolOutput(0, "", "", False, False)

        def read_bytes(self, path, limit):
            return (
                b'<testsuite tests="1" failures="1"><testcase classname="c" name="bad">'
                b'<failure message="AssertionError: x"/></testcase></testsuite>'
            )

    class DockerFake:
        def run(self, *args, **kwargs):
            output = f"oom 2\noom_kill {oom_kills}\n".encode() if args[0] == "exec" else b"false"
            return SimpleNamespace(stdout=output, returncode=0)

    script = CheckScript(id="check", argv=("tool", "{report}"), timeout_s=1, needs=(), suite="pytest")
    monkeypatch.setattr(runner, "_environment", lambda box, script: True)
    command, suite, report, code, cases = _one(
        cast(Docker, DockerFake()), cast(Sandbox, Box()), script, lambda: False
    )
    assert command.exit_code == 0 and suite is not None and report is not None and code == expected
    assert cases[0].id == "c::bad" and cases[0].assertion


@pytest.mark.parametrize("code", ["no_report", "too_large", "malformed", "xml_forbidden"])
def test_rejected_report_cannot_pass(code):
    assert classify(ToolOutput(0, "1 passed", "", False, False), None, code, False) == code


@pytest.fixture
def docker():
    client = Docker("checks-test-" + uuid4().hex)
    yield client
    containers, volumes = client.owned("container"), client.owned("volume")
    for container in containers:
        client.run("rm", "-f", container)
    for volume in volumes:
        client.run("volume", "rm", volume)
    assert not containers and not volumes


def git(repo, *args, data=None):
    result = subprocess.run(
        ("git", "-c", "core.hooksPath=/dev/null", *args),
        cwd=repo,
        input=data,
        env={
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )
    return result.stdout.strip().decode()


def source(tmp_path, content, name="test.js"):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    blob = git(repo, "hash-object", "-w", "--stdin", data=content.encode())
    tree = git(repo, "mktree", data=f"100644 blob {blob}\t{name}\n".encode())
    sha = git(repo, "commit-tree", tree, data=b"fixture\n")
    return SourceTree(repo, sha)


def execute(docker, tree, *, script=None, stop=lambda: False, limits=None):
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    script = script or next(s for s in load_scripts(ROOT) if s.id == "node-test")
    result = run_checks(
        docker,
        tree,
        scripts=(script,),
        grant=grant,
        scope=Scope.REQUEST,
        snapshot_id="snapshot",
        head_sha=tree.sha,
        stop=stop,
        **({"limits": limits} if limits else {}),
    )
    assert docker.owned("container") == docker.owned("volume") == ()
    return result


@pytest.mark.parametrize(
    "body,passed,code",
    [
        ("require('node:test')('works',()=>{});", True, None),
        ("require('node:test')('fails',()=>{throw Error('failure')});", False, "tests_failed"),
        ("", False, "no_cases"),
        ("require('node:test')('skip',{skip:true},()=>{});", False, "no_cases"),
        ("console.log('1 passed'); process.exit(0);", False, "no_report"),
        ("process.kill(process.pid, 'SIGTERM');", False, "killed"),
        ("require('node:fs').symlinkSync('/workspace/test.js',process.argv[2]);", False, "no_report"),
        ("require('node:fs').writeFileSync(process.argv[2],'<testsuite>');", False, "malformed"),
        ("while(true){}", False, "timeout"),
        ("require('node:fs').writeFileSync('/forbidden','x');", False, "tests_failed"),
        ("require('node:fs').writeFileSync('/workspace/fake.xml','<testsuite/>');", False, "tests_failed"),
        (
            "require('node:fs').writeFileSync('/build/fake.xml','<testsuite/>');"
            "require('node:test')('works',()=>{});",
            True,
            None,
        ),
    ],
)
def test_real_node_outcomes(docker, tmp_path, body, passed, code):
    script = next(s for s in load_scripts(ROOT) if s.id == "node-test").model_copy(update={"timeout_s": 2})
    if body.startswith(("console.log('1 passed')", "process.kill")) or "process.argv" in body:
        script = script.model_copy(update={"argv": ("node", "test.js", "{report}")})
    receipt = execute(docker, source(tmp_path, body, "empty.txt" if body == "" else "test.js"), script=script)
    assert receipt.verify is not None and receipt.verify.passed is passed
    assert receipt.failures == (() if code is None else ((script.suite, code),))
    if passed:
        assert receipt.verify.suites[0].executed == 1
        assert len(receipt.reports) == 1 and receipt.reports[0][2] > 0


@pytest.mark.parametrize("need", [Need(module="module_that_does_not_exist"), Need(path="missing/file")])
def test_missing_module_is_blocked(docker, tmp_path, need):
    script = CheckScript(
        id="missing",
        suite="unit",
        argv=("python", "{report}"),
        timeout_s=2,
        needs=(need,),
    )
    receipt = execute(docker, source(tmp_path, ""), script=script)
    assert receipt.blocked == "environment_missing" and receipt.verify is None
    assert receipt.reports == ()


def test_output_is_masked_and_bounded(docker, tmp_path):
    secret = "ghp_" + "aB19" * 10
    body = f"console.log('x'.repeat(3000));console.log('{secret}');require('node:test')('ok',()=>{{}});"
    script = next(s for s in load_scripts(ROOT) if s.id == "node-test")
    receipt = execute(docker, source(tmp_path, body), script=script)
    assert receipt.verify is not None and receipt.verify.passed
    output = receipt.verify.commands[0].output_tail
    assert len(output) <= 2000 and bool(secret not in output)
    assert "withheld" in output


def test_failure_reason_reaches_the_output_tail(docker, tmp_path):
    body = "require('node:test')('sum',()=>require('node:assert').equal(1+1,3,'sum is wrong'));"
    script = next(s for s in load_scripts(ROOT) if s.id == "node-test")
    receipt = execute(docker, source(tmp_path, body), script=script)
    assert receipt.verify is not None and not receipt.verify.passed
    assert "sum is wrong" in receipt.verify.commands[0].output_tail


def test_memory_limit_is_failed(docker, tmp_path):
    body = "const a=[];while(true){a.push(Buffer.alloc(8*1024*1024,1))}"
    receipt = execute(docker, source(tmp_path, body), limits=Limits(memory_bytes=96 * 1024**2))
    assert receipt.verify is not None and not receipt.verify.passed
    assert receipt.failures == (("node-test", "oom"),)


def test_stop_closes_running_sandbox(docker, tmp_path):
    tree = source(tmp_path, "require('node:fs').writeFileSync('/build/started','x');while(true){}")
    started = threading.Event()

    def stop():
        for container in docker.owned("container", role="sandbox"):
            if docker.run("cp", container + ":/build/started", "-", check=False).returncode == 0:
                started.set()
        return started.is_set()

    with pytest.raises(Cancelled):
        script = next(s for s in load_scripts(ROOT) if s.id == "node-test")
        execute(docker, tree, stop=stop, script=script.model_copy(update={"timeout_s": 5}))
    assert started.is_set()
    assert docker.owned("container") == docker.owned("volume") == ()


def test_report_reader_preserves_large_bytes_and_rejects_nonregular(docker, tmp_path):
    from aegisflow.runtime.sandbox import build_spec
    from aegisflow.runtime.tree import import_tree

    grant = Grant(
        install_id=docker.install_id,
        attempt_id="read",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    image = ensure_image(docker, "checks.Dockerfile")
    snapshot = import_tree(docker, tmp_path, grant, image=image)
    box = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image))
    try:
        data = (
            b"<testsuite>" + b" " * (2 * 1024**2) + b'<testcase classname="fixture" name="ok"/></testsuite>'
        )
        assert box.write_file("/build/report.xml", data.decode()).exit_code == 0
        assert (
            hashlib.sha256(box.read_bytes("/build/report.xml", limit=20 * 1024**2)).digest()
            == hashlib.sha256(data).digest()
        )
        assert box.read_file("/build/report.xml").truncated
        with pytest.raises(ValueError, match="too_large"):
            box.read_bytes("/build/report.xml", limit=1024)
        box.run(("ln", "-s", "/build/report.xml", "/build/link"), 2)
        for path in ("/build/link", "/build", "/build/missing"):
            with pytest.raises((DockerError, ValueError)) as error:
                box.read_bytes(path, limit=20 * 1024**2)
            assert str(error.value) in ("docker_failed", "invalid_path")
    finally:
        box.close()
        docker.run("volume", "rm", snapshot.volume)


def test_preexisting_report_rejected_before_command(docker, tmp_path, monkeypatch):
    from aegisflow.quality import runner

    marker = "f" * 32

    class Fixed:
        hex = marker

    monkeypatch.setattr(runner, "uuid4", Fixed)

    def environment(box, script):
        assert box.write_file("/build/" + marker + ".xml", "<testsuite/>").exit_code == 0
        return True

    monkeypatch.setattr(runner, "_environment", environment)
    receipt = execute(docker, source(tmp_path, "require('node:test')('ok',()=>{});"))
    assert receipt.verify is not None and not receipt.verify.passed
    assert receipt.failures == (("node-test", "no_report"),)
    assert receipt.verify.commands[0].exit_code is None


def test_each_script_has_fresh_scratch_and_committed_checkout(docker, tmp_path):
    tree = source(
        tmp_path,
        "const fs=require('node:fs');const assert=require('node:assert');"
        "assert(!fs.existsSync('/build/marker'));fs.writeFileSync('/build/marker','x');"
        "require('node:test')('ok',()=>{});",
    )
    (tree.repo / "test.js").write_text("throw Error('uncommitted');")
    script = next(s for s in load_scripts(ROOT) if s.id == "node-test")
    grant = Grant(
        install_id=docker.install_id,
        attempt_id="multi",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    receipt = run_checks(
        docker,
        tree,
        scripts=(script, script.model_copy(update={"suite": "second"})),
        grant=grant,
        scope=Scope.REQUEST,
        snapshot_id="snapshot",
        head_sha=tree.sha,
        stop=lambda: False,
    )
    assert receipt.verify is not None and receipt.verify.passed
    assert len(receipt.verify.commands) == len(receipt.verify.suites) == len(receipt.reports) == 2
    assert {s.id for s in receipt.verify.suites} == {"node-test", "second"}


@pytest.mark.parametrize("exit_code,expected", [(0, None), (1, "command_failed"), (137, "oom")])
def test_exit_check_has_no_report_and_keeps_first_diagnostic(monkeypatch, exit_code, expected):
    from aegisflow.quality.scripts import load_commands

    check = next(c for c in load_commands(ROOT) if c.id == "typecheck")
    calls = []

    class Box:
        container = "box"

        def run(self, argv, timeout, env=None):
            calls.append((argv, timeout, env))
            return ToolOutput(
                exit_code, "tests/a.ts(2,3): error TS2322: bad\n" + "summary\n" * 1000, "", False, False
            )

        def read_bytes(self, *args, **kwargs):
            raise AssertionError("exit checks must not read JUnit")

    class DockerFake:
        def run(self, *args, **kwargs):
            return SimpleNamespace(stdout=b"false", returncode=0)

    monkeypatch.setattr("aegisflow.quality.runner._environment", lambda *args: True)
    command, suite, report, code, cases = _one(
        cast(Docker, DockerFake()), cast(Sandbox, Box()), check, lambda: False
    )
    assert code == expected
    assert suite is report is None and cases == ()
    assert "tests/a.ts(2,3): error TS2322" in command.output_tail
    assert len(command.output_tail) <= 2000
    assert len(calls) == 1 and calls[0][1] == check.timeout_s
    assert calls[0][2]["NEXT_TELEMETRY_DISABLED"] == "1"
    assert "/build/project" in " ".join(calls[0][0])


def test_long_summary_does_not_hide_the_only_file_from_repair():
    from aegisflow.quality.commands import output_tail

    tail = output_tail("tests/a.ts(2,3): error TS2322: bad\n" + "summary\n" * 1000, "")
    assert "tests/a.ts(2,3): error TS2322" in tail
    assert "diagnostics_omitted" not in tail


@pytest.mark.parametrize("missing", [True, False])
def test_exit_check_missing_tool_is_skipped_without_a_suite(monkeypatch, missing):
    from aegisflow.quality.scripts import load_commands

    script = next(c for c in load_commands(ROOT) if c.id == "lint")

    class Box:
        container = "box"

        def run(self, argv, timeout, env=None):
            return ToolOutput(0, "", "", False, False)

    class DockerFake:
        def run(self, *args, **kwargs):
            return SimpleNamespace(stdout=b"false", returncode=0)

    monkeypatch.setattr("aegisflow.quality.runner._environment", lambda *args: not missing)
    command, suite, report, code, cases = _one(
        cast(Docker, DockerFake()), cast(Sandbox, Box()), script, lambda: False
    )
    assert command.exit_code == 0 and suite is report is code is None and cases == ()
    assert ("skipped: tool_not_installed" in command.output_tail) == missing


@pytest.mark.parametrize("next_project", [True, False])
def test_checks_are_selected_by_tree_facts_not_package_scripts(tmp_path, next_project):
    import json

    from aegisflow.quality.commands import applicable
    from aegisflow.quality.scripts import load_commands

    checks = load_commands(ROOT)
    assert applicable(tmp_path, checks) == ()
    (tmp_path / "tsconfig.json").write_text("{}")
    (tmp_path / "eslint.config.mjs").write_text("export default []")
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "scripts": {"typecheck": "untrusted", "build": "untrusted", "lint": "untrusted"},
                "dependencies": {"next": "16"} if next_project else {},
            }
        )
    )
    selected = applicable(tmp_path, checks)
    assert [c.id for c in selected] == (
        ["typecheck", "lint", "build"] if next_project else ["typecheck", "lint"]
    )
    assert "untrusted" not in str(selected)
    assert ("typegen" in " ".join(selected[0].argv)) == next_project
    assert "--noEmit" in " ".join(selected[0].argv)


@pytest.mark.parametrize("missing_packages", [False, True])
def test_runner_adds_exit_checks_without_changing_suite_receipts(monkeypatch, missing_packages):
    from aegisflow.quality import runner
    from aegisflow.quality.scripts import load_commands
    from aegisflow.runtime.dependencies import DependenciesRejected
    from aegisflow.runtime.sandbox import Snapshot

    def checkout(tree, root):
        (root / "tsconfig.json").write_text("{}")
        (root / "eslint.config.mjs").write_text("export default []")
        (root / "package.json").write_text('{"dependencies":{"next":"16"}}')

    class DockerFake(Docker):
        def owned(self, kind, **kwargs):
            return ("snapshot",) if kind == "volume" else ()

        def run(self, *args, **kwargs):
            return subprocess.CompletedProcess(args, 0, b"false", b"")

    class Box:
        container = "box"

        def run(self, argv, timeout, env=None):
            return ToolOutput(0, "ok", "", False, False)

        def read_bytes(self, path, limit):
            return PASS_XML

        def close(self):
            pass

    monkeypatch.setattr(runner, "checkout", checkout)
    monkeypatch.setattr(runner, "checks_image", lambda docker: "sha256:" + "a" * 64)
    monkeypatch.setattr(
        runner, "import_tree", lambda *args, **kwargs: Snapshot(volume="snapshot", tree_digest="a" * 64)
    )
    specs = []
    monkeypatch.setattr(runner.Sandbox, "start", lambda docker, spec: specs.append(spec) or Box())
    monkeypatch.setattr(
        runner, "_environment", lambda box, script: isinstance(script, CheckScript) or not missing_packages
    )
    suite_id = "pytest" if missing_packages else "node-test"
    script = next(s for s in load_scripts(ROOT) if s.id == suite_id)

    def missing_install(*args, **kwargs):
        raise DependenciesRejected("lockfile_missing")

    grant = Grant(
        install_id="unit",
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    result = run_checks(
        DockerFake("unit"),
        cast(SourceTree, SimpleNamespace(sha="a" * 40)),
        scripts=(script,),
        commands=load_commands(ROOT),
        grant=grant,
        scope=Scope.REQUEST,
        snapshot_id="snapshot",
        head_sha="a" * 40,
        stop=lambda: False,
        install=missing_install if missing_packages else None,
        packages_on=missing_packages,
    )
    assert result.verify is not None and result.verify.passed
    assert tuple(c.cmd for c in result.verify.commands) == (suite_id, "typecheck", "lint", "build")
    assert tuple(s.id for s in result.verify.suites) == (suite_id,)
    assert len(result.reports) == len(result.cases) == 1
    assert all(not spec.grant.writable and spec.network == "none" for spec in specs)
    if missing_packages:
        assert all(c.output_tail == "skipped: tool_not_installed" for c in result.verify.commands[1:])


def test_exit_diagnostics_are_masked_before_truncation():
    from aegisflow.quality.commands import output_tail

    secret = "ghp_" + "aB19" * 10
    first = "tests/a.ts(1,2): error TS2322: wrong type\n"
    output = output_tail(first + secret + "\n" + "summary\n" * 1000, "")
    assert bool(secret not in output) and "withheld" in output
    assert "tests/a.ts(1,2): error TS2322" in output and len(output) <= 2000


def test_related_files_run_first_and_full_suite_catches_unmapped_dynamic_call(docker, tmp_path):
    tree = source(tmp_path, "require('node:test')('smoke',()=>{});", "smoke.test.js")
    smoke = git(tree.repo, "rev-parse", tree.sha + ":smoke.test.js")
    library = git(tree.repo, "hash-object", "-w", "--stdin", data=b"exports.run = (a,b) => b.toString();\n")
    dynamic = git(
        tree.repo,
        "hash-object",
        "-w",
        "--stdin",
        data=b"const lib = require('./lib'); require('node:test')('dynamic',()=>lib['r'+'un'](1));",
    )
    revision = git(
        tree.repo,
        "mktree",
        data=(
            f"100644 blob {smoke}\tsmoke.test.js\n"
            f"100644 blob {library}\tlib.js\n"
            f"100644 blob {dynamic}\tdynamic.test.js\n"
        ).encode(),
    )
    sha = git(tree.repo, "commit-tree", revision, data=b"fixture\n")
    script = next(s for s in load_scripts(ROOT) if s.id == "node-test")
    grant = Grant(
        install_id=docker.install_id,
        attempt_id="related",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    receipt = run_checks(
        docker,
        SourceTree(tree.repo, sha),
        scripts=(script,),
        grant=grant,
        scope=Scope.TASK,
        snapshot_id="snapshot",
        head_sha=sha,
        stop=lambda: False,
        related_tests=("smoke.test.js",),
    )
    assert receipt.verify is not None and not receipt.verify.passed
    assert [c.cmd for c in receipt.verify.commands] == ["related-node-test", "node-test"]
    assert [(s.id, s.executed, s.failed) for s in receipt.verify.suites] == [
        ("related-node-test", 1, 0),
        ("node-test", 2, 1),
    ]
    assert receipt.failures == (("node-test", "tests_failed"),)
