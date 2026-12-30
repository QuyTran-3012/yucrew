"""P1-7: base đổi và duyệt plan được giữ thì QA và review cuối chạy lại trên base mới."""

from datetime import UTC, datetime

from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.delivery.carryover import BaseDecision
from aegisflow.orchestration.base_change import apply_base_change
from aegisflow.orchestration.simulation import read_trace
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_simulation import simulate_to_pr

NEW_BASE = "d" * 40


class Recording:
    def __init__(self, inner):
        self.inner, self.inputs = inner, []

    def run(self, stage_input, output_dir, stop):
        self.inputs.append(stage_input)
        return self.inner.run(stage_input, output_dir, stop)


def test_carried_base_reruns_browser_qa_and_review_before_the_pull_request(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.execution.fake_adapter import FakeAdapter

    adapter = Recording(FakeAdapter(REGISTRY))
    simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "feature", True, adapter
    )
    first = adapter.inputs[-1]
    project, request_id = first.project_id, first.request_id
    before = len(adapter.inputs)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        version = conn.scalar(select(t.plan.c.version).where(t.plan.c.request_id == request_id))
        applied = apply_base_change(
            conn,
            REGISTRY,
            request_id,
            from_base=row.base_sha,
            to_base=NEW_BASE,
            assessed=row,
            plan_version=version,
            decision=BaseDecision(
                outcome="carry",
                reason=None,
                changed_paths=("unrelated.txt",),
                overlap=(),
                patch_applies=True,
            ),
            now=datetime.now(UTC),
        )
    assert applied
    run_jobs(engine, BlobStore(tmp_path / project), adapter)

    with engine.connect() as conn:
        again = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        trace = read_trace(conn, project, request_id)
        artifacts = conn.execute(
            select(t.artifact).where(t.artifact.c.request_id == request_id, t.artifact.c.base_sha == NEW_BASE)
        ).all()
        approvals = conn.scalars(
            select(t.approval.c.gate).where(t.approval.c.request_id == request_id, t.approval.c.active)
        ).all()
    # Duyệt plan và design được mang sang, không lập plan lại.
    assert set(approvals) >= {"plan", "design"}
    assert not any(data.stage_id == "plan" for data in adapter.inputs[before:])
    assert again.status == "pr_open" and again.base_sha == NEW_BASE
    new = {item.kind: item for item in artifacts}
    assert {"verify", "browser_qa", "security", "review", "evidence", "pr"} <= set(new)
    assert new["evidence"].content["browser_qa_id"] == new["browser_qa"].id
    assert new["evidence"].content["review_id"] == new["review"].id
    rerun = [data.stage_id for data in adapter.inputs[before:] if data.base_sha == NEW_BASE]
    assert rerun.index("browser_qa") < rerun.index("review") < rerun.index("open_pr")
    done = [s for s in trace.steps if s.stage_id in ("browser_qa", "review") and s.status == "succeeded"]
    assert [s.stage_id for s in done].count("browser_qa") == 2
    assert [s.stage_id for s in done].count("review") == 2
