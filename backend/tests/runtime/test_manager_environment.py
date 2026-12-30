"""Chuẩn bị riêng cho lượt sửa môi trường, không đụng cache chung."""

import base64
import io
import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.runtime import dependencies as module
from aegisflow.runtime.network import Allow, NetworkPool
from aegisflow.runtime.sandbox import Limits, Snapshot
from tests.runtime.test_dependencies import manifests


@pytest.mark.parametrize("broken", [False, True])
def test_fresh_install_never_reads_or_removes_shared_cache(monkeypatch, tmp_path, broken):
    calls = []
    volumes = set()
    package, lock = manifests()
    key = module.read_lock(package, lock, "registry.test")

    class Docker:
        install_id = "manager-environment"

        def labels(self, **values):
            return ()

        def owned(self, kind, **labels):
            if kind == "volume":
                if labels.get("key") is not None:
                    calls.append("shared_cache")
                    return ("shared",)
                return ("snapshot", "shared", *volumes) if not labels else tuple(volumes)
            return ()

        def run(self, *args, **kwargs):
            calls.append(args)
            if args[:2] == ("volume", "create"):
                volumes.add(args[-1])
            if args[:2] == ("volume", "rm"):
                volumes.discard(args[-1])
            if args[:2] == ("image", "inspect"):
                digest = module.IMAGE.split("@", 1)[1]
                found = [{"Id": digest, "RepoDigests": ["node@" + digest]}]
                return SimpleNamespace(stdout=json.dumps(found).encode(), returncode=0)
            if args[:1] == ("create",):
                return SimpleNamespace(stdout=b"container", returncode=0)
            return SimpleNamespace(stdout=b"", returncode=1 if broken and args[:2] == ("exec", "-i") else 0)

    @contextmanager
    def stream(*args, **kwargs):
        yield io.BytesIO(json.dumps([base64.b64encode(v).decode() for v in (package, lock)]).encode())

    monkeypatch.setattr(module, "stream", stream)
    monkeypatch.setattr(module, "ensure_image", lambda docker: "sha256:" + "a" * 64)
    monkeypatch.setattr(module.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(
        module,
        "RequestNetwork",
        lambda *a, **kw: SimpleNamespace(
            start=lambda: SimpleNamespace(internal="network", proxy_url=None, close=lambda: None)
        ),
    )
    docker = cast(module.Docker, Docker())
    values: dict[str, Any] = dict(
        enabled=True,
        request_id="attempt",
        registry=Allow(host="registry.test", port=443),
        pool=NetworkPool(),
        limits=Limits(),
        deadline_s=10,
    )
    first = module.install_dependencies(docker, Snapshot(volume="snapshot", tree_digest="a" * 64), **values)
    assert first is not None
    calls.clear()
    fresh = None
    if broken:
        with pytest.raises(module.DependenciesRejected, match="^dependencies_failed$"):
            module.install_dependencies(
                docker, Snapshot(volume="snapshot", tree_digest="a" * 64), **values, fresh=True
            )
    else:
        fresh = module.install_dependencies(
            docker, Snapshot(volume="snapshot", tree_digest="a" * 64), **values, fresh=True
        )
        assert fresh is not None and fresh.volume != "shared" and fresh.key != key
    if broken:
        assert not volumes
    else:
        again = module.install_dependencies(
            docker, Snapshot(volume="snapshot", tree_digest="a" * 64), **values, fresh=True
        )
        assert again is not None and fresh is not None and again != fresh
    assert "shared_cache" not in calls
    assert ("volume", "rm", "shared") not in calls
    assert any(isinstance(call, tuple) and call[:2] == ("volume", "create") for call in calls)


def test_checks_prepare_private_database_on_same_code(monkeypatch, tmp_path):
    import sqlite3

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.contracts.artifacts import VerifyCommand
    from aegisflow.contracts.entities import Scope
    from aegisflow.quality import runner
    from aegisflow.quality.junit import read_junit
    from aegisflow.quality.scripts import CheckScript
    from aegisflow.runtime.sandbox import Grant

    specs = []
    sha = "b" * 40
    tree = SimpleNamespace(sha=sha)

    def checkout(actual, root):
        assert actual is tree
        (root / "test.py").write_text("unchanged")

    def start(docker, spec):
        specs.append(spec)
        return SimpleNamespace(spec=spec, close=lambda: None)

    def one(docker, box, script, stop):
        root = tmp_path / box.spec.scratch_volume
        root.mkdir(exist_ok=True)
        with sqlite3.connect(root / "test.sqlite") as database:
            assert database.execute("select count(*) from sqlite_master").fetchone() == (0,)
            database.execute("create table prepared(n integer)")
        suite = read_junit(
            b'<testsuite><testcase classname="database" name="fresh"/></testsuite>', "unit"
        ).to_verify()
        return VerifyCommand(cmd="unit", exit_code=0, duration_s=None, output_tail=""), suite, None, None, ()

    monkeypatch.setattr(runner, "checkout", checkout)
    monkeypatch.setattr(runner, "checks_image", lambda docker: "sha256:" + "a" * 64)
    monkeypatch.setattr(
        runner, "import_tree", lambda *a, **kw: Snapshot(volume="snapshot", tree_digest="a" * 64)
    )
    monkeypatch.setattr(runner.Sandbox, "start", start)
    monkeypatch.setattr(runner, "_one", one)
    docker = SimpleNamespace(owned=lambda *a: (), run=lambda *a: None)
    grant = Grant(
        install_id="test",
        request_id="request",
        attempt_id="attempt",
        generation=1,
        policy_epoch=0,
        writable=False,
    )
    for _ in range(2):
        receipt = runner.run_checks(
            cast(module.Docker, docker),
            cast(SourceTree, tree),
            scripts=(
                CheckScript(id="unit", argv=("python", "{report}"), timeout_s=10, needs=(), suite="unit"),
            ),
            grant=grant,
            scope=Scope.TASK,
            snapshot_id="snapshot",
            head_sha=sha,
            stop=lambda: False,
        )
        assert receipt.verify is not None and receipt.verify.passed and receipt.verify.head_sha == sha
    assert specs[0].scratch_volume != specs[1].scratch_volume
    assert specs[0].snapshot == specs[1].snapshot
    for spec in specs:
        with sqlite3.connect(tmp_path / spec.scratch_volume / "test.sqlite") as database:
            assert database.execute("select name from sqlite_master").fetchall() == [("prepared",)]
