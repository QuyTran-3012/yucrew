"""Mẫu Python dùng công cụ ghim và oracle riêng của Library."""

import importlib
import json
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.library.configuration import config_digest
from aegisflow.library.receipts import _expected, samples

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/library"))
    return importlib.import_module("sample_runner")


def package(root, name, version="1.0", requires=(), records=None):
    info = root / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(
        f"Name: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    )
    module = root / f"{name}.py"
    module.write_text("value = 1\n")
    (info / "RECORD").write_text(
        "".join(
            f"{p},,\n" for p in (records or (module.name, f"{info.name}/METADATA", f"{info.name}/RECORD"))
        )
    )


def test_digest_does_not_depend_on_the_install_path(runner, tmp_path):
    digests = set()
    for home in ("one", "two"):
        source = tmp_path / home / "lib/python3.12/site-packages"
        package(source, "tool")
        info = source / "tool-1.0.dist-info"
        (info / "entry_points.txt").write_text("[console_scripts]\ntool = tool:main\n")
        launcher = tmp_path / home / "bin/tool"
        launcher.parent.mkdir()
        launcher.write_text(f"#!{launcher.parent}/python\n")
        rows = [
            "tool.py,,",
            f"{info.name}/METADATA,,",
            f"{info.name}/entry_points.txt,,",
            f"{info.name}/RECORD,,",
        ]
        rows.append(f"../../../bin/tool,sha256={runner.sha(launcher.read_bytes())},9")
        (info / "RECORD").write_text("\n".join(rows) + "\n")
        target = tmp_path / home / "copy"
        digests.add(runner.python_tools.copy_tools(source, target, {"tool": "1.0"}, runner.tree_digest)[1])
        assert "bin/tool" not in (target / info.name / "RECORD").read_text()
    assert len(digests) == 1


def test_profiles_and_copy(runner, tmp_path):
    assert runner.PROFILES["python"] == {"pytest": "9.2.0", "ruff": "0.17.8"}
    assert runner.PROFILES["fastapi"] == {
        **runner.PROFILES["python"],
        "fastapi": "0.168.4",
        "pydantic": "2.14.4",
        "httpx": "0.29.0",
        "anyio": "4.16.0",
    }
    assert runner.profile_tools("python", None) == ROOT / "backend/.venv/lib/python3.12/site-packages"
    assert runner.profile_tools("fastapi", tmp_path) == tmp_path
    package(tmp_path, "pytest", "9.2.0", ("dep>=1", "absent; python_version<'3'", "extra; extra=='x'"))
    package(tmp_path, "dep")
    versions, digest = runner.copy_tools(tmp_path, tmp_path / "out", {"pytest": "9.2.0"})
    assert versions == {"pytest": "9.2.0", "dep": "1.0"}
    assert digest == runner.tree_digest(tmp_path / "out")
    (tmp_path / "dep.py").write_text("value = 2\n")
    assert runner.copy_tools(tmp_path, tmp_path / "other", {"pytest": "9.2.0"})[1] != digest


@pytest.mark.parametrize(
    "fault,code",
    [
        ("missing", "tool_missing"),
        ("version", "tool_version"),
        ("escape", "tool_path"),
        ("link", "tool_path"),
        ("dependency", "tool_version"),
    ],
)
def test_package_rejections(runner, tmp_path, fault, code):
    package(
        tmp_path,
        "pytest",
        "9.2.0",
        ("dep>=2",) if fault == "dependency" else (),
        ("../outside",) if fault == "escape" else None,
    )
    if fault == "dependency":
        package(tmp_path, "dep")
    if fault == "link":
        (tmp_path / "pytest.py").unlink()
        (tmp_path / "pytest.py").symlink_to(tmp_path.parent / "outside")
    with pytest.raises(runner.Rejected, match=code):
        runner.copy_tools(
            tmp_path,
            tmp_path / "out",
            {"absent" if fault == "missing" else "pytest": "0" if fault == "version" else "9.2.0"},
        )


def test_startup_files_never_copied(runner, tmp_path):
    names = ("evil.pth", "sitecustomize.py", "usercustomize.py", "sitecustomize/__init__.py")
    package(tmp_path, "pytest", "9.2.0", records=("pytest.py", *names))
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("raise RuntimeError\n")
    runner.copy_tools(tmp_path, tmp_path / "out", {"pytest": "9.2.0"})
    assert all(not (tmp_path / "out" / name).exists() for name in names)


@pytest.mark.parametrize(
    "name",
    [
        "conftest.py",
        "pytest.ini",
        "pyproject.toml",
        "ruff.toml",
        ".ruff.toml",
        "setup.cfg",
        "tox.ini",
        "sitecustomize.py",
        "usercustomize.py",
        "evil.pth",
    ],
)
def test_forbidden_before_docker(runner, tmp_path, name):
    class NoDocker:
        install_id = "unused"

        def run(self, *args, **kwargs):
            pytest.fail("container started")

    with pytest.raises(runner.Rejected, match="sample_config_forbidden"):
        runner.execute(
            NoDocker(), tmp_path, "python", {f"nested/{name}": ""}, "test_sample.py", "pytest", None
        )


@pytest.mark.parametrize(
    "body,expected",
    [
        ("# library-expected: test_x.py::test_named\n", "test_x.py::test_named"),
        ("  # library-expected: F821\nx = 1", "F821"),
        ("// library-expected: TS2322", "TS2322"),
        ("x = 1", None),
    ],
)
def test_headers_match_receipts(runner, body, expected):
    assert runner.expected_header(body) == _expected(body) == expected
    if expected:
        item = {"before": {"value.py": "x=0"}, "after": {"value.py": "x=1"}, "test_template": "test_x.py"}
        assert samples("case", item, {"test_x.py": body})[0].expected == expected


@pytest.mark.parametrize(
    "code,accepted", [("F821", True), ("invalid-syntax", False), ("syntax", False), ("F401", False)]
)
def test_ruff_verdict(runner, code, accepted):
    report = {"visited": ["/workspace/a.py"], "diagnostics": [{"id": code, "file": "/workspace/a.py"}]}
    assert runner.verdict(report, "/workspace/a.py", "F821", "ruff")[0] is accepted
    runner.approve_argv(["ruff", "check"])
    with pytest.raises(runner.Rejected, match="command_invalid"):
        runner.approve_argv(["ruff", "check", "--fix"])


@pytest.mark.parametrize(
    "assertion,other,status,accepted",
    [
        (True, False, "failed", True),
        (False, False, "failed", False),
        (True, True, "failed", False),
        (True, False, "passed", False),
    ],
)
def test_pytest_assertion_verdict(runner, assertion, other, status, accepted):
    cases = [{"id": "test_x.py::test_named", "status": status, "assertion": assertion}]
    if other:
        cases.append({"id": "test_x.py::test_other", "status": "failed", "assertion": True})
    report = {"visited": ["/workspace/test_x.py"], "cases": cases}
    assert runner.verdict(report, "/workspace/test_x.py", "test_x.py::test_named", "pytest")[0] is accepted


def test_python_rules_leave_the_other_digests_alone(monkeypatch):
    from aegisflow.library import configuration

    tools = ("tsc", "eslint", "node", "psql")
    before = {tool: config_digest(tool) for tool in (*tools, "ruff")}
    monkeypatch.setitem(configuration.PYTHON_RULES, "python-check-shell", ("S603",))
    assert {tool: config_digest(tool) for tool in tools} == {tool: before[tool] for tool in tools}
    assert config_digest("ruff") != before["ruff"]


def test_prove_selects_pytest(runner, tmp_path, monkeypatch, capsys):
    prove = importlib.import_module("prove")
    from argparse import Namespace

    base = tmp_path / "stacks/python"
    base.mkdir(parents=True)
    (base / "stack.yaml").write_text(
        json.dumps({"sample_profile": "python", "test_templates": ["test_x.py"]})
    )
    (base / "test_x.py").write_text("def test_ok(): assert True\n")
    monkeypatch.setattr(prove, "collect", lambda *_: [])
    monkeypatch.setattr(runner, "shared_tools", lambda *_: nullcontext(None))
    seen = []

    def execute(*args, **kwargs):
        seen.append(args[5])
        return {"accepted": True}

    monkeypatch.setattr(runner, "execute", execute)
    assert prove._prove(Namespace(stack="python", identifier=None, tools=None), object(), tmp_path) == 0
    assert seen == ["pytest"]
    monkeypatch.setattr(prove, "tools_digest", lambda *_: "d")
    monkeypatch.setattr(runner, "image_id", lambda *_: "sha256:i")
    pins = prove.current_pins(
        object(), base, "case", {"test_template": "test_x.py", "before": {}, "after": {}}, None
    )
    assert pins["config_digest"] == config_digest("pytest")
    capsys.readouterr()


@pytest.fixture
def docker(runner):
    client = runner.Docker("library-python-" + uuid4().hex)
    try:
        yield client
    finally:
        runner.cleanup(client)
    assert client.owned("container") == client.owned("volume") == client.owned("network") == ()


@pytest.mark.parametrize(
    "body,expected,accepted,code",
    [
        ("def test_named(): assert True", None, True, "passed"),
        ("def test_named(): assert False", "test_x.py::test_named", True, "matched"),
        (
            "import missing_library_package\ndef test_named(): assert False",
            "test_x.py::test_named",
            False,
            "wrong_reason",
        ),
        ("def test_named():\n while True: pass", "test_x.py::test_named", False, "timeout"),
        (
            "import os\nfrom pathlib import Path\nPath('/tmp/fake.json').write_text('{}')\nos._exit(0)",
            None,
            False,
            "report_missing",
        ),
    ],
)
def test_docker_python(runner, docker, tmp_path, body, expected, accepted, code):
    result = runner.execute(
        docker, tmp_path, "python", {"test_x.py": body}, "test_x.py", "pytest", expected, timeout=3
    )
    assert result["accepted"] is accepted and result["code"] == code


def test_docker_ruff(runner, docker, tmp_path):
    for body, expected in [
        ("def f(x=None): pass", None),
        ("def f(x=[]): pass", "B006"),
        ("def broken(:", "B006"),
    ]:
        result = runner.execute(
            docker,
            tmp_path,
            "python",
            {"a.py": body},
            "a.py",
            "ruff",
            expected,
            check_id="python-check-mutable-default",
        )
        assert result["accepted"] is (body != "def broken(:")


def test_docker_fastapi_lifespan(runner, docker, tmp_path):
    body = """from contextlib import asynccontextmanager
import pytest
from fastapi import FastAPI
from httpx import AsyncClient, ASGITransport
@asynccontextmanager
async def lifespan(app):
    app.state.ready = True
    yield
    app.state.ready = False
app = FastAPI(lifespan=lifespan)
@app.get('/')
async def root(): return {'ready': app.state.ready}
@pytest.fixture
def anyio_backend(): return 'asyncio'
@pytest.mark.anyio
async def test_named():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app), base_url='http://sample') as client:
            response = await client.get('/')
            assert response.json() == {'ready': True}
    assert app.state.ready is False
"""
    result = runner.execute(docker, tmp_path, "fastapi", {"test_x.py": body}, "test_x.py", "pytest", None)
    assert result["accepted"], result["code"]


def test_real_python_tools_include_harness_plugin(runner, tmp_path):
    versions, digest = runner.copy_tools(
        runner.profile_tools("python", None), tmp_path, runner.PROFILES["python"]
    )
    assert versions["anyio"] == "4.16.0"
    assert (tmp_path / "ruff-bin").is_file()
    assert digest == runner.tree_digest(tmp_path)


def test_python_helper_changes_runner_digest(runner, monkeypatch):
    before = runner.runner_digest()
    read_bytes = Path.read_bytes
    helper = runner.ROOT / "tools/library/python_tools.py"

    def changed_bytes(path):
        data = read_bytes(path)
        return data + b"\n" if path == helper else data

    monkeypatch.setattr(Path, "read_bytes", changed_bytes)
    assert runner.runner_digest() != before


def test_docker_teardown_error_is_not_assertion_evidence(runner, docker, tmp_path):
    body = """import pytest
@pytest.fixture
def resource():
    yield
    raise RuntimeError('teardown')
def test_named(resource):
    assert False
"""
    result = runner.execute(
        docker, tmp_path, "python", {"test_x.py": body}, "test_x.py", "pytest", "test_x.py::test_named"
    )
    assert not result["accepted"]


@pytest.mark.parametrize("profile", ["python", "fastapi"])
@pytest.mark.parametrize("command", ["case", "template"])
def test_python_case_and_file_template_selection(runner, tmp_path, monkeypatch, profile, command):
    from argparse import Namespace
    from contextlib import ExitStack

    base = tmp_path / "stacks" / profile
    folder = "cases" if command == "case" else "templates"
    (base / folder).mkdir(parents=True)
    (base / "stack.yaml").write_text(json.dumps({"sample_profile": profile, "checks_path": "checks.json"}))
    (base / "checks.json").write_text("[]")
    (base / "test_x.py").write_text(
        "# library-expected: test_x.py::test_named\ndef test_named(): assert True\n"
    )
    item = (
        {
            "id": "python-example",
            "test_template": "test_x.py",
            "before": {"value.py": "x=0"},
            "after": {"value.py": "x=1"},
        }
        if command == "case"
        else {
            "id": "python-example",
            "test": "test_x.py",
            "placeholders": [],
            "path_pattern": "value.py",
            "content": "x=1",
        }
    )
    (base / folder / "example.json").write_text(json.dumps(item))
    seen = []

    def execute(*args, **kwargs):
        assert "value.py" in args[3] and "test_x.py" in args[3]
        seen.append(args[5])
        return {"accepted": True}

    monkeypatch.setattr(runner, "execute", execute)
    args = Namespace(
        library=tmp_path, stack=profile, command=command, identifier=None, tools=None, write_receipts=False
    )
    with ExitStack() as resources:
        receipt = runner._run_library(args, object(), resources, {}, None)[0]
    assert receipt["accepted"]
    assert seen == (["pytest", "pytest"] if command == "case" else ["pytest"])


def test_ruff_binary_is_from_source_environment_and_version_checked(runner, tmp_path):
    from subprocess import CompletedProcess
    from unittest.mock import patch

    source = tmp_path / "env/lib/python3.12/site-packages"
    package(source, "ruff", "0.17.8")
    binary = tmp_path / "env/bin/ruff"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"binary")
    with patch.object(
        runner.python_tools.subprocess, "run", return_value=CompletedProcess([], 0, b"ruff 0.17.8\n")
    ) as probe:
        runner.copy_tools(source, tmp_path / "out", {"ruff": "0.17.8"})
        assert probe.call_args.args[0] == [str(binary), "--version"]
        assert (tmp_path / "out/ruff-bin").read_bytes() == b"binary"
    with patch.object(
        runner.python_tools.subprocess, "run", return_value=CompletedProcess([], 0, b"ruff 0.17.7\n")
    ):
        with pytest.raises(runner.Rejected, match="tool_version"):
            runner.copy_tools(source, tmp_path / "wrong", {"ruff": "0.17.8"})
    binary.unlink()
    binary.symlink_to(tmp_path / "outside")
    with pytest.raises(runner.Rejected, match="tool_path"):
        runner.copy_tools(source, tmp_path / "link", {"ruff": "0.17.8"})


def test_python_config_restriction_does_not_change_other_profiles(runner, tmp_path):
    runner.build_tree(tmp_path, {"pyproject.toml": "[project]\nname='example'\n"})
    assert (tmp_path / "pyproject.toml").is_file()


def test_pinned_python_versions_are_exact(runner, tmp_path):
    package(tmp_path, "pytest", "9.2.0+local")
    with pytest.raises(runner.Rejected, match="tool_version"):
        runner.copy_tools(tmp_path, tmp_path / "out", {"pytest": "9.2.0"})


def test_pytest_requires_an_executed_test(runner):
    report = {
        "visited": ["/workspace/test_x.py"],
        "cases": [{"id": "test_x.py::test_named", "status": "skipped", "assertion": False}],
    }
    assert not runner.verdict(report, "/workspace/test_x.py", None, "pytest")[0]


def test_python_check_rules_are_explicit():
    from aegisflow.library.configuration import PYTHON_RULES

    assert PYTHON_RULES == {
        "fastapi-check-blocking-io": ("ASYNC210", "ASYNC212", "ASYNC230", "ASYNC251"),
        "fastapi-check-client-timeout": ("S113",),
        "python-check-async-blocking": ("ASYNC210", "ASYNC220", "ASYNC221", "ASYNC222", "ASYNC251"),
        "python-check-dangling-task": ("RUF006",),
        "python-check-mutable-default": ("B006",),
        "python-check-loop-closure": ("B023",),
        "python-check-shell": ("S602",),
        "sqlalchemy-check-built-sql": ("S608",),
    }
