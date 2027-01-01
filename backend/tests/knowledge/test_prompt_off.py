"""Truy hồi tắt: prompt và manifest giống từng byte bản trước khi có truy hồi."""

import hashlib

import pytest
from sqlalchemy import event, select

from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from tests.context.test_resolver import _config_and_registry
from tests.orchestration.test_stage_context import _prepare, prepared

LLM_STAGES = sorted(key for key, stage in _config_and_registry()[0].stages.items() if stage.kind == "llm")
# Lấy bằng chính `snapshot` trên mã trước khi thêm truy hồi (cd298ca).
# `learn` lấy lại ở K20 7a: prompt và hợp đồng đề xuất đổi có chủ ý.
# Lấy lại cả tám ở K32 S1: câu thứ tự ưu tiên trong khung đổi có chủ ý; trả khung cũ thì ra đúng mốc cũ.
# K32: lấy lại cả mười sau khi dữ liệu mẫu tính lại digest của plan và thêm thiết kế hệ thống.
BEFORE = {
    "implement": "fdd481cc0385a4e0be83c00d456528c3f5e1fda0e307abc8c3ffa3e0a5b7c518",
    "intake": "ead11ca03f5d3d4853c62cd58d942b0de27421f66056032163c4e39f63b18656",
    "learn": "02f6b21e9219f748d15d2d4cd872a9256db7f9b743b1c4abdf030006eeeb1a93",
    "plan": "7db0e2d038ee98466aa0d822d66e514726c5645490dc8ae413c44e6f96077549",
    "reproduce": "5ce77576a4c3ef05cbb0524f0828d7d49cf02f280c26d8419ecbce1663043f08",
    "review": "922aa05fcf07162f17ebb8d9e0a6457fc5a733db47ab6a250008bab6f04eab76",
    "system_design": "d7d4e569506003d838be0d56e177d7df3dfe7df810d70084e542ec064746b2cd",
    "system_design_review": "88da2426e62b1d309226fb9b43bec485a7e9d1e986653f933f13476c0877a80d",
    "ui_design": "957f7a24f68119d792f165e2747447a93a829a34a77771bb7bb71d87155442a7",
    "ui_prototype": "3cf11f6670b12ff0e021a2b611a2750e563b48e4cef9b6336ec2cdf6d8d12679",
}


@pytest.fixture
def fixed(monkeypatch, run_seed, db, tmp_path):
    """Đầu vào không phụ thuộc giờ commit, prompt và skill của sản phẩm."""
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2026-01-01T00:00:00Z")

    def make(stage_id):
        item = prepared(stage_id, run_seed, db, tmp_path)
        prompts = dict.fromkeys(item["config"].prompts, "OWN PROMPT")
        item["config"] = item["config"].model_copy(
            update={"prompts": prompts, "skills": (), "digest": "a" * 64}
        )
        return item

    return make


def snapshot(engine, item, packet):
    names = ("manifest", "parts", "dropped", "manifest_digest", "prompt_digest", "estimated_tokens")
    with engine.connect() as conn:
        row = conn.execute(
            select(*(t.context_manifest.c[name] for name in names)).where(
                t.context_manifest.c.attempt_id == item["lease"].attempt_id
            )
        ).one()
    return hashlib.sha256(packet.text.encode() + canonical_json([*row])).hexdigest()


@pytest.mark.parametrize("stage_id", LLM_STAGES)
def test_off_is_byte_identical_and_reads_no_knowledge_table(engine, fixed, stage_id):
    item = fixed(stage_id)
    statements = []

    def record(conn, cursor, statement, *rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        context = _prepare(item, engine)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert statements and not any("knowledge" in statement for statement in statements)
    assert snapshot(engine, item, context.packet) == BEFORE[stage_id]
