from datetime import UTC, datetime
from hashlib import sha256

import pytest

from aegisflow.contracts.entities import ErrorKind
from aegisflow.delivery.candidate import Checkpoint, DeliveryRejected, assemble
from aegisflow.delivery.git import diff_trees, run_git
from tests.delivery.test_candidate import repo  # noqa: F401
from tests.orchestration.conftest import run_seed  # noqa: F401
from tests.orchestration.test_routed_adapter import Harness, case  # noqa: F401

CASES = ("new", "delete", "rename-in", "rename-out", "test-config", "symlink")


def change(root, kind):
    inside = root / "src/planner.ts"
    outside = root / "outside.txt"
    if kind == "new":
        (root / "new.txt").write_text("new\n")
    elif kind == "delete":
        outside.unlink()
    elif kind == "rename-in":
        outside.rename(root / "src/moved.ts")
    elif kind == "rename-out":
        inside.rename(root / "moved.txt")
    elif kind == "test-config":
        (root / "pytest.ini").write_text("[pytest]\naddopts = -x\n")
    else:
        (root / "src/link.ts").symlink_to("planner.ts")


@pytest.mark.parametrize("kind", CASES)
def test_adapter_refuses_scope_changes(engine, case, tmp_path, kind):  # noqa: F811
    item = case(files={"outside.txt": "outside\n", "pytest.ini": "[pytest]\n"})
    lab = Harness(engine, item, tmp_path)
    original = lab.diff

    def collect(snapshot, base, allowed_files):
        change(lab.copies[snapshot.volume], kind)
        return original(snapshot, base, allowed_files)

    lab.adapter.diff = collect
    result = lab.run()
    expected = ErrorKind.ARTIFACT_INVALID if kind == "symlink" else ErrorKind.SCOPE_VIOLATION
    assert result.error_kind == expected
    assert not tuple(item["output"].iterdir())


@pytest.mark.parametrize("kind", CASES)
def test_assemble_refuses_scope_changes(repo, kind):  # noqa: F811
    bare, base, _, _ = repo
    index = bare.parent / "scope-index"
    run_git(bare, "read-tree", base, index=index)
    blob = run_git(bare, "hash-object", "-w", "--stdin", input=b"old\n").strip().decode()
    # Tạo base chung và patch chưa qua kiểm tra trong Git index.
    for name in ("src/planner.ts", "outside.txt", "pytest.ini"):
        run_git(bare, "update-index", "--add", "--cacheinfo", "100644", blob, name, index=index)
    seeded = run_git(bare, "write-tree", index=index).strip().decode()
    if kind in ("delete", "rename-in"):
        run_git(
            bare, "update-index", "--index-info", input=b"0 " + b"0" * 40 + b"\toutside.txt\n", index=index
        )
    if kind == "rename-out":
        run_git(
            bare, "update-index", "--index-info", input=b"0 " + b"0" * 40 + b"\tsrc/planner.ts\n", index=index
        )
    name = {
        "new": "new.txt",
        "rename-in": "src/moved.ts",
        "rename-out": "moved.txt",
        "test-config": "pytest.ini",
        "symlink": "src/link.ts",
    }.get(kind)
    if name:
        new_blob = (
            blob
            if kind.startswith("rename")
            else run_git(bare, "hash-object", "-w", "--stdin", input=b"changed\n").strip().decode()
        )
        run_git(
            bare,
            "update-index",
            "--add",
            "--cacheinfo",
            "120000" if kind == "symlink" else "100644",
            new_blob,
            name,
            index=index,
        )
    changed = run_git(bare, "write-tree", index=index).strip().decode()
    patch = diff_trees(bare, seeded, changed)
    cp = Checkpoint(
        task_key="task",
        depends_on=(),
        allowed_files=("src/**",),
        patch=patch,
        patch_sha256=sha256(patch).hexdigest(),
    )
    with pytest.raises(DeliveryRejected) as exc:
        assemble(bare, seeded, (cp,), ("task",), message="test", at=datetime(2026, 1, 1, tzinfo=UTC))
    assert exc.value.code == "scope_violation"


@pytest.mark.parametrize("kind", ["outside", "symlink", "delete", "rename", "test-config"])
def test_dirty_accepted_diff_never_pushes(small_lab, monkeypatch, kind):
    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.delivery import checkpoints
    from aegisflow.delivery.git import apply_patch
    from aegisflow.orchestration.relay import redeliver
    from tests.orchestration.conftest import REGISTRY
    from tests.orchestration.test_routed_adapter import HANDOFF

    lab = small_lab
    injected = []
    refused = []

    def spy(*args, **kwargs):
        try:
            return assemble(*args, **kwargs)
        except DeliveryRejected as error:
            refused.append(error.code)
            raise

    # Engine gộp mọi DeliveryRejected thành artifact_invalid; spy giữ lại lý do thật.
    monkeypatch.setattr(checkpoints, "assemble", spy)

    def handoff(data, work):
        path = work / ("src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs")
        path.write_text(path.read_text().replace("25", "50"))
        if data.task_key == "TASK-002" and not injected:
            with lab.engine.connect() as conn:
                row = conn.execute(
                    select(t.artifact.c.id, t.artifact.c.blob_sha256)
                    .join(t.task, t.task.c.id == t.artifact.c.task_id)
                    .where(
                        t.artifact.c.request_id == data.request_id,
                        t.task.c.key == "TASK-001",
                        t.artifact.c.kind == "diff",
                    )
                ).one()
            with lab.store.open(row.blob_sha256) as stream:
                original = stream.read()
            tree = apply_patch(lab.clone, lab.base, original)
            index = lab.root / "dirty-index"
            run_git(lab.clone, "read-tree", tree, index=index)

            # Mỗi ca đụng một file ngoài quyền của cả hai task.
            def put(name, mode="100644", content=b"target\n"):
                blob = run_git(lab.clone, "hash-object", "-w", "--stdin", input=content).decode().strip()
                run_git(lab.clone, "update-index", "--add", "--cacheinfo", mode, blob, name, index=index)

            def drop(name):
                line = b"0 " + b"0" * 40 + b"\t" + name.encode() + b"\n"
                run_git(lab.clone, "update-index", "--index-info", input=line, index=index)

            if kind == "outside":
                put("outside.txt")
            elif kind == "symlink":
                put("src/link.mjs", "120000")
            elif kind == "delete":
                drop("data/seed.json")
            elif kind == "rename":
                content = run_git(lab.clone, "cat-file", "blob", f"{lab.base}:README.md")
                drop("README.md")
                put("NOTES.md", content=content)
            else:
                put("package.json", content=b'{"scripts":{"test":"true"}}\n')
            changed = run_git(lab.clone, "write-tree", index=index).decode().strip()
            patch = diff_trees(lab.clone, lab.base, changed)
            digest = lab.store.write(patch)
            with lab.engine.begin() as conn:
                conn.execute(
                    update(t.artifact)
                    .where(t.artifact.c.id == row.id)
                    .values(blob_sha256=digest, sha256=digest, size_bytes=len(patch))
                )
            injected.append(True)
        return HANDOFF

    lab.script["handoff"] = handoff
    row = lab.run()
    assert injected
    for _ in range(5):
        if row.status != "running":
            break
        with lab.engine.begin() as conn:
            conn.execute(
                update(t.stage_run)
                .where(t.stage_run.c.request_id == row.id, t.stage_run.c.status == "queued")
                .values(not_before=None)
            )
        redeliver(lab.engine, REGISTRY)
        row = lab.resume(row)
    assert row.status in ("blocked", "failed")
    assert refused and set(refused) == {"scope_violation"}, (row.blocked_reason, refused)
    assert not lab.pushes and lab.github.creates == 0 and not lab.github.pulls
    refs = run_git(lab.remote, "for-each-ref", "--format=%(refname)", "refs/heads/aegisflow/")
    assert not refs
