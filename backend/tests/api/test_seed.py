import ast
import json
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables
from aegisflow.testing.seed import seed


def _snapshots() -> list[dict]:
    return json.loads((Path(__file__).parents[1] / "fixtures" / "studio-seed.json").read_text())


def test_seed_counts_every_table_and_keeps_a_request(db, owner, tmp_path):
    snapshots = _snapshots()
    seed(db, BlobStore(tmp_path), snapshots, member_of=set(), actor_id=owner)
    snapshot = snapshots[0]
    project_id = snapshot["projectId"]
    expected = {
        "project": len(snapshots),
        "stream_counter": 1,
        "request": len(snapshot["requests"]),
        "task": len(snapshot["tasks"]),
        "stage_run": len(snapshot["stageRuns"]),
        "attempt": len(snapshot["attempts"]),
        "usage_record": sum(len(item["usage"] or ()) for item in snapshot["attempts"]),
        "artifact": len(snapshot["artifacts"]),
        "plan": sum(len(item["plans"]) for item in snapshot["requests"]),
        "design_revision": sum(len(item["designs"]) for item in snapshot["requests"]),
        "gate": len(snapshot["gates"]),
        "approval": sum(item.get("approval") is not None for item in snapshot["gates"]),
        "approval_carryover": sum(len(item["carryovers"]) for item in snapshot["requests"]),
        "request_diff": len(snapshot["diffs"]),
        "pr_check": len(snapshot["prChecks"]),
        "manager_decision": len(snapshot["managerDecisions"]),
        "event": len(snapshot["events"]),
    }
    for name, count in expected.items():
        table = getattr(tables, name)
        query = select(func.count()).select_from(table)
        if "project_id" in table.c:
            query = query.where(table.c.project_id == project_id)
        assert db.scalar(query) == count

    for row in db.execute(select(tables.attempt).where(tables.attempt.c.project_id == project_id)):
        assert row.executor == "simulated"
        assert row.outcome == (("failed" if row.error_kind else "passed") if row.ended_at else None)

    request = next(item for item in snapshot["requests"] if item["plans"] and item["carryovers"])
    row = (
        db.execute(
            select(tables.request).where(
                tables.request.c.project_id == project_id,
                tables.request.c.id == request["data"]["request_id"],
            )
        )
        .mappings()
        .one()
    )
    assert row["title"] == request["title"]
    assert row["description"] == request["description"]
    assert row["merge"] == request["merge"]
    assert row["revision"] == request["revision"]
    plan = request["plans"][0]
    plan_row = (
        db.execute(
            select(tables.plan).where(
                tables.plan.c.project_id == project_id,
                tables.plan.c.request_id == request["data"]["request_id"],
                tables.plan.c.version == plan["data"]["version"],
            )
        )
        .mappings()
        .one()
    )
    assert plan_row["payload"] == plan["data"]
    gate = next(item for item in snapshot["gates"] if item.get("approval"))
    approval = (
        db.execute(
            select(tables.approval).where(
                tables.approval.c.project_id == project_id,
                tables.approval.c.id == gate["decisionId"],
            )
        )
        .mappings()
        .one()
    )
    assert approval["actor_id"] == owner
    assert approval["decision"] == "rejected"
    assert approval["active"] is gate["active"]


def test_usage_null_has_no_row_and_every_blob_verifies(db, owner, tmp_path):
    snapshots = _snapshots()
    store = BlobStore(tmp_path)
    seed(db, store, snapshots, member_of=set(), actor_id=owner)
    assert db.scalar(select(func.count()).select_from(tables.usage_record)) == sum(
        len(item["usage"] or ()) for snapshot in snapshots for item in snapshot["attempts"]
    )
    for row in db.execute(select(tables.artifact.c.blob_sha256, tables.artifact.c.size_bytes)):
        assert store.verify(row.blob_sha256)
        with store.open(row.blob_sha256) as handle:
            assert len(handle.read()) == row.size_bytes


def test_seed_twice_fails_on_primary_key(engine, owner, tmp_path):
    snapshots = _snapshots()
    with engine.begin() as conn:
        seed(conn, BlobStore(tmp_path), snapshots, member_of=set(), actor_id=owner)
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            seed(conn, BlobStore(tmp_path), snapshots, member_of=set(), actor_id=owner)


def test_membership_is_only_added_for_requested_projects(db, owner, tmp_path):
    snapshots = _snapshots()
    member_of = {snapshots[0]["projectId"]}
    seed(db, BlobStore(tmp_path), snapshots, member_of=member_of, actor_id=owner)
    assert db.scalars(select(tables.project_member.c.project_id)).all() == list(member_of)


def test_unknown_snapshot_actor_fails_without_inserting(db, owner, tmp_path):
    snapshots = _snapshots()
    snapshots[0]["events"][0]["payload"]["actor"] = "unknown-actor"
    with pytest.raises(ValueError, match="unknown_seed_actor"):
        seed(db, BlobStore(tmp_path), snapshots, member_of=set(), actor_id=owner)
    assert db.scalar(select(func.count()).select_from(tables.project)) == 0


def test_product_code_never_imports_the_seed():
    root = Path(tables.__file__).parents[1]
    for package in ("api", "admin", "execution"):
        for path in (root / package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or "", *(f"{node.module}.{alias.name}" for alias in node.names)]
                assert not any(name.startswith("aegisflow.testing") for name in names), path
