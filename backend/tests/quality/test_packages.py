"""Phép kiểm nhận gói đã cài: luật chọn chạy với Docker giả."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.execution.checks import run_verify, stoppable_install
from aegisflow.quality import runner
from aegisflow.quality.runner import Cancelled, run_checks
from aegisflow.quality.scripts import load_scripts
from aegisflow.runtime.dependencies import Dependencies, DependenciesRejected
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.sandbox import Grant, Limits, Snapshot, build_spec
from tests.quality.test_runner import PASS_XML, git

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "sha256:" + "0" * 64
SCRIPTS = {script.id: script for script in load_scripts(ROOT)}
PACKAGE = json.dumps({"dependencies": {"tiny": "1.0.0"}})
GRANT = Grant(
    install_id="install",
    attempt_id="attempt",
    request_id="request",
    generation=1,
    policy_epoch=1,
    writable=False,
)


class FakeDocker(Docker):
    """Chỉ biết volume nào đang có và ghi lại lệnh."""

    def __init__(self):
        super().__init__("install")
        self.volumes, self.commands = set(), []

    def owned(self, kind, **kv):
        return tuple(sorted(self.volumes)) if kind == "volume" else ()

    def run(self, *args, **kwargs):
        self.commands.append(args)
        if args[:2] == ("volume", "rm"):
            self.volumes.discard(args[2])
        return cast(Any, SimpleNamespace(stdout=b"false", returncode=0))


class Lab:
    def __init__(self, monkeypatch, tmp_path):
        self.docker, self.repo = FakeDocker(), tmp_path / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.trees: dict[str, dict[str, bytes | None]] = {}
        self.boxes: list[tuple[str, ...]] = []
        self.installs: list[str] = []
        monkeypatch.setattr(runner, "checks_image", lambda docker: IMAGE)
        monkeypatch.setattr(runner, "import_tree", self.import_tree)
        monkeypatch.setattr(runner, "Sandbox", SimpleNamespace(start=self.start))

    def commit(self, files):
        for path in self.repo.iterdir():
            if path.name != ".git":
                path.unlink()
        for name, content in files.items():
            (self.repo / name).write_text(content)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "change")
        return SourceTree(self.repo, git(self.repo, "rev-parse", "HEAD"))

    def import_tree(self, docker, root, grant, *, image):
        volume = f"tree-{len(self.trees)}"
        self.trees[volume] = {
            path.name: path.read_bytes() if path.is_file() else None for path in root.iterdir()
        }
        docker.volumes.add(volume)
        return Snapshot(volume=volume, tree_digest="a" * 64)

    def start(self, docker, spec):
        argv = spec.argv()
        self.boxes.append(argv)
        mounted = any("/workspace/node_modules" in arg for arg in argv)

        class Box:
            container = "box"

            def run(self, command, timeout, env=None):
                missing = command[-1].startswith("node_modules/") and not mounted and "is_file" in command[3]
                return ToolOutput(int(missing), "", "", False, False)

            def read_bytes(self, path, limit):
                return PASS_XML

            def close(self):
                pass

        return Box()

    def install(self, docker, snapshot, *, deadline_s):
        """Như bộ cài thật: mỗi file lock một volume."""
        self.installs.append(snapshot.volume)
        assert 0 < deadline_s <= 600
        lock = self.trees[snapshot.volume].get("package-lock.json")
        if lock is None:
            raise DependenciesRejected("lockfile_missing")
        volume = "deps-" + lock.decode()
        docker.volumes.add(volume)
        return Dependencies(volume=volume, key="b" * 64)

    def run(self, tree, *names, install: Any = None, on=True, stop=lambda: False):
        return run_checks(
            self.docker,
            tree,
            scripts=tuple(SCRIPTS[name] for name in names),
            grant=GRANT,
            scope=Scope.REQUEST,
            snapshot_id="snapshot",
            head_sha=tree.sha,
            stop=stop,
            install=install or self.install,
            packages_on=on,
        )

    def verify(self, head, base, *, install: Any = None, on=True):
        return run_verify(
            docker=self.docker,
            clone=self.repo,
            stage_input=cast(
                Any, SimpleNamespace(task_key=None, base_sha=base.sha, head_sha=head.sha, snapshot_id="s")
            ),
            plan=cast(Any, SimpleNamespace(required_suites=("vitest",))),
            scripts=tuple(SCRIPTS.values()),
            source=None,
            candidate=cast(Any, SimpleNamespace(head_sha=head.sha)),
            grant=GRANT,
            stop=lambda: False,
            install=install or self.install,
            packages_on=on,
        )


@pytest.fixture
def lab(monkeypatch, tmp_path):
    return Lab(monkeypatch, tmp_path)


def mounts(argv):
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == "--mount"]


def test_node_scripts_get_the_packages_and_python_scripts_do_not(lab):
    tree = lab.commit({"package.json": PACKAGE, "package-lock.json": "one"})
    receipt = lab.run(tree, "pytest", "node-test", "vitest")
    assert receipt.verify is not None and receipt.verify.passed
    assert lab.installs == ["tree-0"]
    packages = "type=volume,src=deps-one,dst=/workspace/node_modules,readonly"
    assert [packages in mounts(argv) for argv in lab.boxes] == [False, True, True]
    for argv in lab.boxes:
        assert argv[argv.index("--network") + 1] == "none"
        assert "type=volume,src=tree-0,dst=/workspace,readonly" in mounts(argv)
        for flag in ("--read-only", "--memory", "--pids-limit", "--cpus"):
            assert flag in argv
    # Workspace chỉ đọc nên điểm gắn phải nằm sẵn trong snapshot.
    assert "node_modules" in lab.trees["tree-0"]
    assert lab.docker.volumes == {"deps-one"}


def test_head_and_base_install_their_own_lock_file(lab):
    base = lab.commit({"package.json": PACKAGE, "package-lock.json": "old"})
    head = lab.commit({"package.json": PACKAGE, "package-lock.json": "new"})
    result = lab.verify(head, base)
    assert result.error_kind is None and result.outputs["verify.json"]
    assert lab.installs == ["tree-0", "tree-1"]
    assert [
        [item for item in mounts(argv) if "node_modules" in item][0].split(",")[1] for argv in lab.boxes
    ] == ["src=deps-new", "src=deps-old"]


@pytest.mark.parametrize(
    "answer,code",
    [("dependencies_disabled", "dependencies_disabled"), (None, "environment_missing")],
    ids=["declares packages", "declares none"],
)
def test_setting_off_names_itself_only_when_it_is_the_cause(lab, answer, code):
    def install(docker, snapshot, *, deadline_s):
        if answer:
            raise DependenciesRejected(answer)

    tree = lab.commit({"package.json": PACKAGE})
    receipt = lab.run(tree, "vitest", install=install, on=False)
    assert (receipt.verify, receipt.blocked) == (None, code)
    assert not any("node_modules" in item for argv in lab.boxes for item in mounts(argv))
    assert "node_modules" not in lab.trees["tree-0"]
    result = lab.verify(tree, tree, install=install, on=False)
    assert (result.error_kind, result.detail) == (ErrorKind.ENVIRONMENT_MISSING, code)


def test_setting_off_leaves_scripts_without_that_need_alone(lab):
    tree = lab.commit({"package.json": PACKAGE})
    receipt = lab.run(tree, "pytest", "node-test", on=False)
    assert receipt.verify is not None and receipt.verify.passed
    assert lab.installs == []


def test_python_only_checks_never_install(lab):
    tree = lab.commit({"package.json": PACKAGE})
    receipt = lab.run(tree, "pytest")
    assert receipt.verify is not None and receipt.verify.passed
    assert lab.installs == [] and "node_modules" not in lab.trees["tree-0"]


REJECTED = ["lockfile_missing", "lockfile_unsupported", "dependencies_failed", "dependencies_too_large"]


@pytest.mark.parametrize("code", REJECTED)
def test_rejected_install_blocks_before_any_check_runs(lab, code):
    def install(docker, snapshot, *, deadline_s):
        raise DependenciesRejected(code)

    tree = lab.commit({"package.json": PACKAGE, "package-lock.json": "one"})
    receipt = lab.run(tree, "node-test", "vitest", install=install)
    assert (receipt.verify, receipt.blocked, lab.boxes) == (None, code, [])
    result = lab.verify(tree, tree, install=install)
    assert (result.error_kind, result.detail) == (ErrorKind.ENVIRONMENT_MISSING, code)
    assert lab.docker.volumes == set()


def test_base_that_cannot_install_blocks_instead_of_skipping_the_comparison(lab):
    base = lab.commit({"package.json": PACKAGE})
    head = lab.commit({"package.json": PACKAGE, "package-lock.json": "new"})
    result = lab.verify(head, base)
    assert (result.error_kind, result.detail) == (ErrorKind.ENVIRONMENT_MISSING, "lockfile_missing")
    assert not result.outputs


def test_base_without_a_package_file_is_still_only_skipped(lab):
    base = lab.commit({"README.md": "seed"})
    head = lab.commit({"package.json": PACKAGE, "package-lock.json": "new"})
    result = lab.verify(head, base)
    assert result.error_kind is None and result.outputs["verify.json"]
    assert lab.installs == ["tree-0"]


def test_file_in_place_of_node_modules_and_unknown_volume_are_refused(lab):
    tree = lab.commit({"package.json": PACKAGE, "node_modules": "text"})
    assert lab.run(tree, "vitest").blocked == "dependencies_failed"
    tree = lab.commit({"package.json": PACKAGE, "package-lock.json": "one"})
    unknown = Dependencies(volume="never-created", key="b" * 64)
    assert lab.run(tree, "vitest", install=lambda *a, **kw: unknown).blocked == "dependencies_failed"
    assert lab.boxes == []


@pytest.mark.parametrize("outcome", ["installed", "rejected"])
def test_cancel_during_install_starts_no_check(lab, outcome):
    stopped = threading.Event()

    def install(docker, snapshot, *, deadline_s):
        stopped.set()
        if outcome == "rejected":
            raise DependenciesRejected("dependencies_failed")
        return lab.install(docker, snapshot, deadline_s=deadline_s)

    tree = lab.commit({"package.json": PACKAGE, "package-lock.json": "one"})
    with pytest.raises(Cancelled):
        lab.run(tree, "vitest", install=install, stop=stopped.is_set)
    assert lab.boxes == [] and "tree-0" not in lab.docker.volumes


def test_stop_removes_only_the_containers_of_this_install():
    stopped, gone = threading.Event(), threading.Event()
    asked, removed = [], []

    class Containers(FakeDocker):
        def owned(self, kind, **kv):
            asked.append((kind, kv))
            return () if gone.is_set() else ("mine",)

        def run(self, *args, **kwargs):
            removed.append(args)
            gone.set()
            return super().run(*args, **kwargs)

    def install(docker, snapshot, *, deadline_s):
        assert not asked
        stopped.set()
        assert gone.wait(5)
        raise DependenciesRejected("dependencies_failed")

    with pytest.raises(DependenciesRejected):
        stoppable_install(install, "attempt", stopped.is_set)(Containers(), object(), deadline_s=5)
    assert removed == [("rm", "-f", "mine")]
    assert set((kind, kv["role"], kv["request"]) for kind, kv in asked) == {
        ("container", "dependencies", "attempt")
    }


@pytest.mark.parametrize(
    "mount",
    [
        "type=volume,src=deps,dst=/workspace/node_modules",
        "type=volume,src=deps,dst=/workspace,readonly",
        "type=bind,src=/etc,dst=/workspace/node_modules,readonly",
        "type=volume,src=a,src=/etc,dst=/workspace/node_modules,readonly",
    ],
)
def test_sandbox_refuses_any_other_extra_mount(mount):
    snapshot = Snapshot(volume="tree", tree_digest="a" * 64)
    with pytest.raises(ValidationError):
        build_spec(GRANT, snapshot, Limits(), image=IMAGE, dependencies=mount)
