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
BEFORE = {
    "implement": "39b46eeb46b7a13af44608440bb835cdc3265fc33db4db0ebc52287bb319bed4",
    "intake": "6588e9ba74e5bd388abc1da27602b4908826b194585cf7190f099127b941a41f",
    "learn": "7aee1e53810e30ee3c8825c080dbc0e7b8ef21b2daf2a15dd734f99698265365",
    "plan": "1a46b6744cceeb2ed679b1d7e7886c97952036a3a45394f0444efa7468354323",
    "reproduce": "d96b654945b086a11bfaea3df236289c7ec49317f6776e3626a7c3481bfa8a95",
    "review": "b568dcae74f20844a731d0101a6b0f5c4d670eda11a79404d2eeba784bb9a043",
    "ui_design": "248b057e120b1ea041662a3ed34dbb15b4e44f5a3eb67db9bc4006de9ca49dc0",
    "ui_prototype": "f558e892592b51d499403e4336c97d38bad260b4286b928b7820a0dbd4a408b1",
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
