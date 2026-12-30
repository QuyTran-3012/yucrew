"""Phép kiểm chạy thật trong sandbox với volume gói chỉ đọc."""

import base64
import hashlib
import io
import json
import runpy
import tarfile
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.bootstrap.scaffold import build
from aegisflow.bootstrap.templates import load_templates, render_old_template
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.entities import Scope
from aegisflow.execution.checks import stoppable_install
from aegisflow.quality.runner import Cancelled, run_checks
from aegisflow.quality.scripts import CheckScript, Need, load_scripts
from aegisflow.runtime.dependencies import Dependencies, install_dependencies
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant, ensure_image
from tests.bootstrap.scaffold_support import OPTIONS, SEED, TEMPLATE, agreement, rendered
from tests.quality.test_runner import git

ROOT = Path(__file__).resolve().parents[3]
MODULES = ROOT / "web"
_fixture = runpy.run_path(str(ROOT / "backend/tests/runtime/dependency_fixture.py"))
dependency_lab = _fixture["dependency_lab"]
SCRIPT = CheckScript(
    id="tiny",
    argv=("node", "--test", "--test-reporter=junit", "--test-reporter-destination={report}"),
    timeout_s=60,
    needs=(Need(path="node_modules/tiny/index.js"),),
    suite="tiny",
)
TEST = """const test=require('node:test'),assert=require('node:assert'),fs=require('node:fs');
test('uses the package',()=>assert.equal(require('tiny'),42));
test('packages are read-only',()=>{
 for(const path of ['node_modules/new.js','node_modules/tiny/index.js'])
  assert.throws(()=>fs.writeFileSync('/workspace/'+path,'x'),{code:'EROFS'});
});
test('only loopback',()=>assert.deepEqual(Object.keys(require('node:os').networkInterfaces()),['lo']));
"""


def commit(tmp_path, files):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q")
    for path, content in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fixture")
    return SourceTree(repo, git(repo, "rev-parse", "HEAD"))


def check(docker, tree, script, install, stop=lambda: False):
    return run_checks(
        docker,
        tree,
        scripts=(script,),
        grant=Grant(
            install_id=docker.install_id,
            attempt_id=uuid4().hex,
            request_id="request",
            generation=1,
            policy_epoch=1,
            writable=False,
        ),
        scope=Scope.REQUEST,
        snapshot_id="snapshot",
        head_sha=tree.sha,
        stop=stop,
        install=install,
        packages_on=True,
    )


def offline(lab, tmp_path):
    """Cây dùng gói của registry giả, cùng bộ cài thật trỏ vào registry đó."""
    docker, address, _, tarball, _ = lab
    snapshot, args, _ = _fixture["install"](lab)
    docker.run("volume", "rm", snapshot.volume)
    package, raw = _fixture["manifests"](
        resolved=f"https://{address}/tiny.tgz",
        integrity="sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode(),
    )
    tree = commit(tmp_path, {"package.json": package, "package-lock.json": raw, "a.test.js": TEST.encode()})

    def install(docker, snapshot, *, deadline_s):
        return install_dependencies(docker, snapshot, **(args | {"deadline_s": deadline_s}))

    return tree, install


def test_offline_registry_packages_reach_the_check_sandbox(dependency_lab, tmp_path):
    docker = dependency_lab[0]
    tree, install = offline(dependency_lab, tmp_path)
    downloads = []
    for _ in range(2):  # lần hai dùng lại volume theo khóa của file lock
        receipt = check(docker, tree, SCRIPT, install)
        assert receipt.verify is not None and receipt.verify.passed, (
            receipt.blocked,
            receipt.verify and receipt.verify.commands[0].output_tail,
        )
        [(_, cases)] = receipt.cases
        assert [case.status for case in cases] == ["passed"] * 3
        assert len(docker.owned("volume")) == len(docker.owned("volume", role="dependencies")) == 1
        assert docker.owned("container", role="sandbox") == ()
        downloads.append(_fixture["request_count"](docker, dependency_lab[4]))
    assert downloads[0] == downloads[1] > 0


def test_stop_interrupts_a_running_npm(dependency_lab, tmp_path):
    docker, server = dependency_lab[0], dependency_lab[4]
    tree, install = offline(dependency_lab, tmp_path)
    docker.run("exec", server, "touch", "/tmp/block")  # registry giữ yêu cầu 30 giây
    stopped, finished, seen = threading.Event(), threading.Event(), []

    def watch():
        while not finished.wait(0.1):
            if _fixture["request_count"](docker, server):
                seen.append(time.monotonic())
                stopped.set()
                return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        with pytest.raises(Cancelled):
            check(docker, tree, SCRIPT, stoppable_install(install, "fixture", stopped.is_set), stopped.is_set)
        ended = time.monotonic()
    finally:
        finished.set()
        watcher.join()
    assert seen and ended - seen[0] < 20
    assert docker.owned("container", role="dependencies") == docker.owned("volume") == ()


def closure(lock, full=False):
    """Gói mà vitest và ca kiểm của template cần, tính theo file lock của template."""
    found: set[str] = set()
    queue = [("", name) for name in ("vitest", "vite", "react", "react-dom")]
    if full:
        queue += [
            ("", name) for group in ("dependencies", "devDependencies") for name in lock[""].get(group, {})
        ]
    while queue:
        parent, name = queue.pop()
        while (path := (parent + "/" if parent else "") + "node_modules/" + name) not in lock:
            if not parent:
                break
            parent = parent.rpartition("/node_modules/")[0]
        if path not in lock or path in found:
            continue
        found.add(path)
        entry = lock[path]
        optional = {k for k, v in entry.get("peerDependenciesMeta", {}).items() if v.get("optional")}
        for group in ("dependencies", "optionalDependencies", "peerDependencies"):
            queue += [(path, child) for child in entry.get(group, {}) if child not in optional]
    return found


def installed_packages(full=False):
    """Đúng phiên bản template khóa và có sẵn trên máy; thiếu hoặc lệch một gói thì None."""
    template = load_templates(ROOT).templates["next-web"]["1.0.1"]
    lock = json.loads(template.files["package-lock.json"])["packages"]
    present = []
    for path in sorted(closure(lock, full)):
        manifest = MODULES / path / "package.json"
        if not manifest.is_file():
            if lock[path].get("optional"):  # bản nhị phân của hệ điều hành khác
                continue
            return None
        if json.loads(manifest.read_bytes())["version"] != lock[path]["version"]:
            return None
        present.append(path)
    return present


@pytest.fixture(scope="module")
def real_packages(request):
    paths = installed_packages(getattr(request, "param", False))
    if paths is None:
        pytest.skip("web/node_modules không có đúng các gói template khóa")
    docker = Docker("packages-test-" + uuid4().hex)
    volume = "dependencies-" + uuid4().hex
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path in paths:
            tar.add(
                MODULES / path,
                path.removeprefix("node_modules/"),
                # Gói lồng bên trong là mục riêng của file lock.
                filter=lambda item: None if item.name.endswith("/node_modules") else item,
            )
    try:
        docker.run("volume", "create", *docker.labels(role="dependencies"), volume)
        docker.run(
            "run",
            "--rm",
            "-i",
            *docker.labels(role="fixture"),
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,src={volume},dst=/deps",
            ensure_image(docker),
            "tar",
            "--no-same-owner",
            "-xf",
            "-",
            "-C",
            "/deps",
            stdin=archive.getvalue(),
            timeout=120,
        )
        yield docker, lambda *args, **kwargs: Dependencies(volume=volume, key="a" * 64)
    finally:
        for container in docker.owned("container"):
            docker.run("rm", "-f", container)
        for item in docker.owned("volume"):
            docker.run("volume", "rm", item)


VITEST = next(script for script in load_scripts(ROOT) if script.id == "vitest")


@pytest.mark.parametrize(
    "profile,options", [("P1", {}), ("P3", {"domains": ["billing", "coverage"]})], ids=["P1", "P3"]
)
def test_rendered_template_passes_its_own_vitest(real_packages, tmp_path, profile, options):
    docker, install = real_packages
    scaffold = build(agreement(profile, **options), TEMPLATE, {"README.md": SEED})
    expected = sorted(name for task in scaffold.tasks for name in task.tests)
    files = {file.path: file.content.encode() for file in rendered(profile, **options).files}
    receipt = check(docker, commit(tmp_path, files), VITEST, install)
    assert receipt.verify is not None and receipt.verify.passed, (
        receipt.blocked,
        receipt.verify and receipt.verify.commands[0].output_tail,
    )
    [(_, cases)] = receipt.cases
    assert sorted(case.id for case in cases) == expected
    assert len(expected) == 1 + len(options.get("domains", ()))


def test_project_with_es_modules_loads_its_config(real_packages, tmp_path):
    """Dự án ESM: cách nạp mặc định của vite ghi file vào node_modules/.vite-temp."""
    docker, install = real_packages
    files = {file.path: file.content.encode() for file in rendered("P1").files}
    files["package.json"] = json.dumps(json.loads(files["package.json"]) | {"type": "module"}).encode()
    receipt = check(docker, commit(tmp_path, files), VITEST, install)
    assert receipt.failures == () and receipt.verify is not None and receipt.verify.passed


def test_the_withdrawn_version_fails_its_own_vitest(real_packages, tmp_path):
    docker, install = real_packages
    old = load_templates(ROOT).templates["next-web"]["1.0.0"]
    files = {f.path: f.content.encode() for f in render_old_template(old, OPTIONS | {"profile": "P1"}).files}
    receipt = check(docker, commit(tmp_path, files), VITEST, install)
    assert receipt.verify is not None and not receipt.verify.passed
    # Agent sửa lỗi chỉ có đoạn này để biết vì sao hỏng.
    assert "Error" in receipt.verify.commands[0].output_tail
    # File kiểm hỏng ngay lúc nạp nên không có ca nào mang tên thật.
    [(_, cases)] = receipt.cases
    path = "src/features/welcome/welcome-feature.test.tsx"
    assert [(case.id, case.status) for case in cases] == [(f"{path}::{path}", "failed")]


@pytest.mark.parametrize("real_packages", [True], indirect=True, ids=["all-tools"])
def test_next_verify_checks_clean_type_lint_and_existing_base(real_packages, tmp_path):
    from aegisflow.contracts.artifacts import Plan, Verify
    from aegisflow.delivery.candidate import Candidate
    from aegisflow.execution.adapter import StageInput
    from aegisflow.execution.checks import run_verify
    from aegisflow.quality.scripts import load_commands

    docker, install = real_packages
    files = {file.path: file.content.encode() for file in rendered("P1").files}
    clean = commit(tmp_path, files)
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    commands = load_commands(ROOT)
    stage = StageInput.model_construct(
        task_key=None, touches_ui=False, base_sha=clean.sha, snapshot_id="snapshot"
    )

    def verify(tree, base):
        result = run_verify(
            docker=docker,
            clone=tree.repo,
            stage_input=stage.model_copy(update={"base_sha": base}),
            plan=Plan.model_construct(required_suites=("vitest",)),
            scripts=(VITEST,),
            command_checks=commands,
            source=None,
            candidate=Candidate.model_construct(head_sha=tree.sha),
            grant=grant,
            stop=lambda: False,
            install=install,
            packages_on=True,
        )
        assert result.error_kind is None, result.detail
        return Verify.model_validate_json(result.outputs["verify.json"])

    passed = verify(clean, clean.sha)
    assert passed.passed, tuple((c.cmd, c.output_tail) for c in passed.commands)
    assert {c.cmd for c in passed.commands} == {"vitest", "typecheck", "lint", "build"}
    assert all("skipped:" not in c.output_tail for c in passed.commands), tuple(
        (c.cmd, c.output_tail) for c in passed.commands
    )
    assert all("baseline_failed" not in c.output_tail for c in passed.commands), tuple(
        (c.cmd, c.output_tail) for c in passed.commands
    )
    assert {s.id for s in passed.suites} == {"vitest"}
    path = "src/features/welcome/welcome-feature.test.tsx"
    target = clean.repo / path
    original = target.read_text()
    target.write_text(original + "\nconst typeProblem: string = 42;\nvoid typeProblem;\n")
    git(clean.repo, "add", path)
    git(clean.repo, "commit", "-q", "-m", "type fixture")
    broken = SourceTree(clean.repo, git(clean.repo, "rev-parse", "HEAD"))
    failed = verify(broken, clean.sha)
    typecheck = next(c for c in failed.commands if c.cmd == "typecheck")
    assert not failed.passed and typecheck.exit_code != 0
    assert path in typecheck.output_tail and "TS2322" in typecheck.output_tail
    existing = verify(broken, broken.sha)
    assert existing.passed, tuple((c.cmd, c.output_tail) for c in existing.commands)
    assert "baseline_failed" in next(c for c in existing.commands if c.cmd == "typecheck").output_tail
    target.write_text(original + "\nconst lintProblem = <div>don't</div>;\nvoid lintProblem;\n")
    git(clean.repo, "add", path)
    git(clean.repo, "commit", "-q", "-m", "lint fixture")
    lint_tree = SourceTree(clean.repo, git(clean.repo, "rev-parse", "HEAD"))
    linted = verify(lint_tree, clean.sha)
    lint = next(c for c in linted.commands if c.cmd == "lint")
    assert not linted.passed and lint.exit_code != 0 and path in lint.output_tail
    assert not (clean.repo / ".next").exists()
    assert not (clean.repo / "tsconfig.tsbuildinfo").exists()
