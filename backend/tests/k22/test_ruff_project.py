"""Ruff kiểm mã project với cấu hình và cây tool của Library."""

import hashlib
import importlib.util
import json
from uuid import uuid4

import pytest

from aegisflow.contracts.library import LibraryCheck, LibraryReference, LibraryScope
from aegisflow.library.checks import CheckLimits, _files, run_library_checks
from aegisflow.library.configuration import PROFILES, config_digest, tree_digest
from aegisflow.library.resolver import Resolution, ResolvedItem
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant
from tests.k22.test_c19 import ROOT, commits


def resolution(stack="python", **updates):
    data = json.loads((ROOT / "library/stacks/typescript/checks.json").read_text())[0]
    data.update(id="python-check-mutable-default", tool="ruff", tool_version="0.17.8", argv=["ruff", "check"])
    data.update(updates)
    check = LibraryCheck.model_validate(data)
    scope = LibraryScope(path="app", stack_id=stack, versions={})
    item = ResolvedItem(
        reference=LibraryReference(
            release_digest="a" * 64, item_id=check.id, item_digest="b" * 64, kind="check"
        ),
        kind="check",
        scopes=(scope,),
        text=check.model_dump_json(),
        tokens=1,
    )
    return Resolution(items=(item,), omitted=(), available_templates=(), parts=(), total_tokens=1)


def test_python_file_selection(tmp_path):
    repo, (_, head) = commits(
        tmp_path,
        {},
        {
            "app/a.py": "x = 1",
            "app/b.pyi": "x: int",
            "app/c.js": "x",
            # Cấu hình của project không được vào hộp chạy Ruff.
            "app/ruff.toml": "exclude = ['*']",
            "app/.ruff.toml": "",
            "app/pyproject.toml": "[tool.ruff]",
            "app/link.py": None,
            "else/a.py": "x",
        },
    )
    item = resolution().items[0]
    assert set(_files(repo, head, item, "ruff", CheckLimits(), item.scopes)) == {"app/a.py", "app/b.pyi"}


def test_missing_python_tools(tmp_path):
    report = run_library_checks(
        Docker("ruff-missing"),
        tmp_path,
        base_sha="a" * 40,
        head_sha="b" * 40,
        resolution=resolution(),
        tools_dir=tmp_path,
        grant=Grant(
            install_id="ruff-missing",
            attempt_id="test",
            request_id="test",
            generation=0,
            policy_epoch=0,
            writable=False,
        ),
        stop=lambda: False,
    )
    assert report.checks[0].state == "tool_missing"


@pytest.fixture
def docker():
    client = Docker("ruff-test-" + uuid4().hex)
    yield client
    assert client.owned("container") == client.owned("volume") == client.owned("network") == ()


@pytest.fixture(scope="module")
def installed_python(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("python_tools_test", ROOT / "tools/library/python_tools.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    directory = tmp_path_factory.mktemp("ruff-tools")
    digests = {
        profile: module.copy_tools(
            ROOT / "backend/.venv/lib/python3.12/site-packages",
            directory / "python" / profile,
            PROFILES[profile],
            tree_digest,
        )[1]
        for profile in ("python", "fastapi")
    }
    tag = (
        "aegisflow-sandbox:"
        + hashlib.sha256((ROOT / "deploy/runtime/checks.Dockerfile").read_bytes()).hexdigest()
    )
    image = (
        Docker("ruff-image-read").run("image", "inspect", "--format", "{{.Id}}", tag).stdout.decode().strip()
    )
    return directory, digests, image.removeprefix("sha256:")


def run_python(docker, tmp_path, installed, before, after, stack="python", **updates):
    repo, (base, head) = commits(tmp_path, before, after)
    directory, digests, image = installed
    options = dict(
        tool_digest=digests[stack],
        image_digest=image,
        config_digest=config_digest("ruff"),
        baseline_allowed=True,
    )
    options.update(updates)
    return run_library_checks(
        docker,
        repo,
        base_sha=base,
        head_sha=head,
        resolution=resolution(stack, **options),
        tools_dir=directory,
        grant=Grant(
            install_id=docker.install_id,
            attempt_id=uuid4().hex,
            request_id="test",
            generation=0,
            policy_epoch=0,
            writable=False,
        ),
        stop=lambda: False,
    ).checks[0]


def test_docker_ruff_baseline_and_hostile_project(docker, tmp_path, installed_python):
    bad = "def f(arg=[]):  # noqa: B006\n    return arg\n"
    files = {
        "app/--bad name.py": bad,
        "app/ruff.toml": 'exclude = ["*"]\n[lint.per-file-ignores]\n"*" = ["B006"]\n',
        "app/link.py": None,
        "app/other.js": "bad",
        "else/a.py": bad,
    }
    result = run_python(docker, tmp_path, installed_python, files, files)
    assert result.state == "passed"
    assert [(f.path, f.rule_id, f.line, f.new) for f in result.findings] == [
        ("app/--bad name.py", "B006", 1, False)
    ]


def test_docker_ruff_new_fault_and_syntax(docker, tmp_path, installed_python):
    result = run_python(
        docker,
        tmp_path,
        installed_python,
        {},
        {"app/a.py": "x = 1\ndef f(arg=[]):\n    return arg\n", "app/b.py": "def broken(:\n    pass\n"},
    )
    assert result.state == "failed"
    assert ("app/a.py", "B006", 2, True) in [(f.path, f.rule_id, f.line, f.new) for f in result.findings]
    assert any(f.path == "app/b.py" and f.rule_id == "invalid-syntax" and f.new for f in result.findings)


def test_docker_ruff_tool_changed(docker, tmp_path, installed_python):
    assert (
        run_python(docker, tmp_path, installed_python, {}, {}, tool_digest="c" * 64).state == "tool_changed"
    )


def test_distinct_node_and_python_scopes(tmp_path):
    repo, (_, head) = commits(
        tmp_path, {}, {"app/a.py": "x = 1", "app/web/b.py": "x = 1", "app/web/b.js": "x"}
    )
    item = resolution().items[0]
    scopes = (*item.scopes, LibraryScope(path="app/web", stack_id="nodejs", versions={}))
    assert set(_files(repo, head, item, "ruff", CheckLimits(), scopes)) == {"app/a.py"}


def test_copy_python_tree_rejects_bad_entries(tmp_path):
    from aegisflow.library.configuration import Rejected
    from aegisflow.library.ruff_check import copy_python_tools

    source = tmp_path / "python"
    source.mkdir()
    with pytest.raises(Rejected, match="tool_missing"):
        copy_python_tools(source, tmp_path / "out", "0.17.8")
    (source / "ruff-bin").write_bytes(b"ruff")
    (source / "escape").symlink_to(tmp_path)
    with pytest.raises(Rejected, match="tool_path"):
        copy_python_tools(source, tmp_path / "out2", "0.17.8")


def test_other_ruff_argv_is_sample_only(tmp_path):
    report = run_library_checks(
        Docker("ruff-sample"),
        tmp_path,
        base_sha="a" * 40,
        head_sha="b" * 40,
        resolution=resolution(argv=["ruff", "check", "--fix"]),
        tools_dir=None,
        grant=Grant(
            install_id="ruff-sample",
            attempt_id="test",
            request_id="test",
            generation=0,
            policy_epoch=0,
            writable=False,
        ),
        stop=lambda: False,
    )
    assert report.checks[0].state == "sample_only"


def test_docker_python_and_fastapi_checks_work_in_one_project(docker, tmp_path, installed_python):
    """Hai profile có mã băm khác nhau; cài cả hai thì không check nào báo tool_changed."""
    assert installed_python[1]["python"] != installed_python[1]["fastapi"]
    fault = {
        "app/a.py": "import requests\n\n\nasync def f():\n    requests.get('http://a.test', timeout=1)\n"
    }
    result = run_python(
        docker, tmp_path, installed_python, {}, fault, stack="fastapi", id="fastapi-check-blocking-io"
    )
    assert result.state == "failed"
    assert [(f.rule_id, f.line) for f in result.findings] == [("ASYNC210", 5)]


def test_docker_python_tools_of_a_missing_profile(docker, tmp_path, installed_python):
    directory = tmp_path / "install"
    (directory / "python").mkdir(parents=True)
    result = run_python(docker, tmp_path, (directory, *installed_python[1:]), {}, {"app/a.py": "x = 1"})
    assert result.state == "tool_missing"
