"""Lượt chạy lại giữ đầu vào và ghi usage khi đổi tài khoản."""

from sqlalchemy import select

from aegisflow.db import tables as t
from tests.orchestration.test_claim_route import account, profile
from tests.orchestration.test_quota_wait import Adapter, llm_seed, model_case, run  # noqa: F401


def test_account_change_replays_inputs_and_books_usage(engine, db, model_case):  # noqa: F811
    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        first_account = account(conn, position=1)
        second_account = account(conn, position=2)

    class PartialAdapter(Adapter):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            return result.model_copy(update={"usage_complete": False}) if len(self.seen) == 1 else result

    adapter = PartialAdapter(engine)
    run(engine, case, adapter)
    run(engine, case, adapter)
    first, second = adapter.seen
    assert (first.route.account_id, second.route.account_id) == (first_account, second_account)
    assert first.cli == second.cli == "claude"
    assert (
        first.base_sha,
        first.head_sha,
        first.task_key,
        first.artifacts,
        first.owner_feedback,
        first.carried_bases,
    ) == (
        second.base_sha,
        second.head_sha,
        second.task_key,
        second.artifacts,
        second.owner_feedback,
        second.carried_bases,
    )
    with engine.connect() as conn:
        usage = conn.execute(
            select(t.usage_record).where(t.usage_record.c.attempt_id == first.attempt_id)
        ).all()
    assert len(usage) == 1
    assert usage[0].payload["cli"] == "claude"
