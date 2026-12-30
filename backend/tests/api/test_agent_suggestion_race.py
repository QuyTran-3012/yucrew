"""Nháp tạo tay và nháp từ đề xuất không được cùng mở cho một stage."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as Waiting

import pytest
from sqlalchemy import func, insert, select, text

from aegisflow.db import tables as t
from tests.api.test_agent_suggestions import command, product, ready, seed, view

__all__ = ("product", "ready", "seed")


def test_suggestion_waits_for_a_manual_draft_of_the_same_stage(client, signed_in, seed, engine, ready):
    make, _, stage = seed
    _, identifier, _, _ = make()
    item = view(client, identifier)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as conn:
            # Đúng khóa và thứ tự của lệnh tạo nháp bằng tay, chưa commit.
            conn.execute(text("SELECT pg_advisory_xact_lock(485901231)"))
            conn.execute(
                insert(t.agent_draft).values(
                    id="manual",
                    base_version=ready[1].version,
                    changes={"stageId": stage, "data": {"prompts": {stage: "Manual text"}}},
                    author_id=conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner")),
                )
            )
            pending = pool.submit(command, client, signed_in, identifier, item)
            with pytest.raises(Waiting):
                pending.result(timeout=1.5)
        answer = pending.result(timeout=20)
    assert answer.status_code == 409 and answer.json()["code"] == "draft_exists"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
