"""Kiểm hàng rào đầu ra trước khi phát hoặc lưu."""

import random
import re
import time
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from aegisflow.api.secret_filter import find_secrets
from aegisflow.ask_manager.output import (
    Block,
    Draft,
    Finding,
    Open,
    RawAnswer,
    Table,
    clean,
    parse,
    to_markdown,
)
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import ToolResult

SOURCE = Source(kind="request", project_id="p", source_id="r")
OTHER = Source(kind="agent_version", project_id=None, source_id="v")
REFS = {"S1": SOURCE, "S2": OTHER}
RESULT = ToolResult(
    name="counts",
    columns=("value",),
    rows=((7,),),
    sources=(SOURCE,),
    as_of=datetime(2026, 12, 27, tzinfo=UTC),
)


def text_of(block: Block) -> str:
    assert isinstance(block, (Finding, Draft))
    return block.text


def answer(blocks, *, allow_draft=False, results=()):
    raw = RawAnswer.model_validate({"blocks": blocks})
    return clean(raw, REFS, results, allow_draft=allow_draft)


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "[]",
        '{"blocks":NaN}',
        "[" * 10000 + "]" * 10000,
        '{"blocks":[],"extra":1}',
        'prefix {"blocks":[]}',
        '{"blocks":[]}' + "x" * 65536,
        '{"blocks":[],"blocks":[]}',
        '{"blocks":[{"kind":"table","result":true}]}',
    ],
)
def test_parse_rejects_invalid_without_exception(raw):
    assert parse(raw) is None


def test_parse_fence_and_contracts():
    raw = parse('```json\n{"blocks":[{"kind":"finding","text":"ok","refs":[]}]}\n```')
    assert raw is not None and isinstance(raw.blocks, tuple)
    with pytest.raises(ValidationError):
        raw.blocks = ()
    assert parse('{"blocks":[]}') is not None
    assert parse('{"blocks":[]}\ud800') is None


@pytest.mark.parametrize(
    "text",
    [
        "<<b>script>alert(1)</script>",
        "[a]([b](http://x))",
        "![x][y]\n[y]: https://x",
        '<B\n title="x">ok</B><!-- hi -->',
        "&lt;script&gt;x&lt;/script&gt;",
        "%3CSCRIPT%3Ex%3C/SCRIPT%3E",
        "HTTPS://x WWW.x JaVaScRiPt:alert(1) DATA:text/plain,x",
        "https:\u200b//x",
        "[label](https://x)",
        "[label][x]\n[x]: https://x",
    ],
)
def test_nested_encoded_links_and_html(text):
    result = answer([{"kind": "finding", "text": text, "refs": []}])
    out = "".join(text_of(b) for b in result.blocks if hasattr(b, "text"))
    assert not re.search(r"<[a-z]|\]\(|://|www\.|javascript:|data:", out, re.I)
    assert "![" not in out and "<!--" not in out
    assert "\u200b" not in out


def test_labels_homographs_controls_and_citations():
    result = answer(
        [{"kind": "finding", "text": "[label](https://x) һttp text\x00\u202e", "refs": ["S1", "REQ-999"]}]
    )
    assert text_of(result.blocks[0]) == "label һttp text"
    assert isinstance(result.blocks[0], Finding)
    assert result.blocks[0].refs == ("S1",)
    assert result.sources == tuple(sorted((SOURCE, OTHER)))
    assert not result.no_source
    assert answer([{"kind": "maybe", "text": "unknown", "refs": ["REQ-999"]}]).no_source


def test_table_numbers_and_open_kind():
    result = answer(
        [
            {"kind": "table", "result": 99},
            {"kind": "table", "result": 0},
            {"kind": "open", "screen": "registry", "ref": "S1"},
            {"kind": "open", "screen": "run", "ref": "S1"},
        ],
        results=(RESULT,),
    )
    assert isinstance(result.blocks[0], Table)
    assert len(result.blocks) == 3 and result.blocks[0].result == 0
    assert isinstance(result.blocks[1], Open) and isinstance(result.blocks[2], Open)
    assert result.blocks[1].ref is None and result.blocks[2].ref == "S1"
    assert not result.no_source


def test_secrets_split_and_hidden_and_draft():
    secret = "sk-" + "a" * 28
    for pieces in ((secret[:10], secret[10:]), (secret[:8] + "\u200b" + secret[8:], "safe")):
        result = answer([{"kind": "finding", "text": p, "refs": []} for p in pieces])
        assert not find_secrets(result.model_dump_json().encode())
        assert all(text_of(b) == "[withheld: secret]" for b in result.blocks)
    draft = {"kind": "draft", "text": "[x](https://x) <b>prompt</b>"}
    assert not answer([draft]).blocks
    assert text_of(answer([draft], allow_draft=True).blocks[0]) == draft["text"]
    blocked = answer([{"kind": "draft", "text": secret}], allow_draft=True)
    assert isinstance(blocked.blocks[0], Draft)
    assert blocked.blocks[0].reason == "secret"


def test_limits_and_empty():
    result = answer([{"kind": "finding", "text": "x" * 4100, "refs": []}] * 30)
    assert len(result.blocks) == 24
    assert all(len(text_of(b)) <= 4000 and text_of(b).endswith("[cut]") for b in result.blocks)
    draft = answer([{"kind": "draft", "text": "x" * 17000}], allow_draft=True)
    assert len(text_of(draft.blocks[0])) == 16000
    assert not answer([{"kind": "finding", "text": "<b></b>", "refs": []}]).blocks


def test_random_fixed_point():
    rng = random.Random(21401)
    pieces = [
        "<<b>script>",
        "[a]([b](http://x))",
        "![x][y]",
        "\n[y]: https://x",
        "&lt;b&gt;",
        "%253Cb%253E",
        "\u200b",
        "www.x",
        "DATA:x",
        "safe",
        "sk-" + "r" * 28,
        "](http://x)",
    ]
    for _ in range(500):
        result = answer([{"kind": "finding", "text": "".join(rng.choices(pieces, k=8)), "refs": []}])
        text = "".join(text_of(b) for b in result.blocks)
        assert not re.search(r"<[a-z]|\]\(|://", text, re.I)
        assert not find_secrets(text.encode())
        again = answer([b.model_dump() for b in result.blocks])
        assert again == result


def test_markdown_table_escapes_and_sections():
    tool = RESULT.model_copy(update={"columns": ("a|b",), "rows": (("x|y\n[z](https://x)<b>",),)})
    result = answer(
        [
            {"kind": "table", "result": 0},
            {"kind": "finding", "text": "*fact*", "refs": ["S1"]},
            {"kind": "maybe", "text": "_guess_", "refs": []},
        ],
        results=(tool,),
    )
    md = to_markdown(result, (tool,), ("Dữ liệu cho thấy", "Có thể do, chưa chắc chắn"))
    assert "Dữ liệu cho thấy" in md and "Có thể do, chưa chắc chắn" in md
    assert "\\*fact\\*" in md and "\\_guess\\_" in md
    assert "x\\|y" in md and "\\[z\\]" in md and "&lt;b&gt;" in md
    assert "](" not in md and "://" + "x" not in md
    assert "\nx" not in md


def test_markdown_table_is_contiguous_and_function_values_only():
    result = answer([{"kind": "table", "result": 0}], results=(RESULT,))
    md = to_markdown(result, (RESULT,))
    assert "| value |\n| --- |\n| 7 |" in md
    assert result.sources == tuple(sorted((SOURCE, OTHER)))
    assert "What the data shows" in md and "Possible reasons, not certain" in md


def test_markdown_secret_split_across_encoded_cells():
    secret = "sk-" + "q" * 28
    tool = RESULT.model_copy(
        update={
            "columns": ("a", "b"),
            "rows": ((secret[:10] + "&#8203;", secret[10:]),),
        }
    )
    result = answer([{"kind": "table", "result": 0}], results=(tool,))
    md = to_markdown(result, (tool,))
    withheld = "[withheld: secret]" in md
    safe = secret[10:] not in md
    assert withheld and safe


def test_unstable_encoding_is_withheld():
    text = "<b>"
    for _ in range(20):
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    result = answer([{"kind": "finding", "text": text, "refs": []}])
    assert text_of(result.blocks[0]) == "[withheld: unstable]"


@pytest.mark.parametrize(
    "text",
    [
        "REQ-128: failed at gate: tests",
        "Lý do: hết giờ lúc 12:30",
        "fewer than < 5 runs and > 3 tokens",
        "stage:plan data: 12 rows",
    ],
)
def test_ordinary_text_is_kept(text):
    raw = RawAnswer.model_validate({"blocks": [{"kind": "finding", "text": text}]})
    block = clean(raw, {}, (), allow_draft=False).blocks[0]
    assert isinstance(block, Finding) and block.text == text


@pytest.mark.parametrize("piece", ["![", "a.", "[", "<", "<!--", "%25", "&amp;", "a:", "www.", "[a](", "://"])
def test_long_hostile_text_is_quick(piece):
    text = (piece * 60_000)[:60_000]
    raw = RawAnswer.model_validate({"blocks": [{"kind": "finding", "text": text}]})
    started = time.process_time()
    clean(raw, {}, (), allow_draft=False)
    assert time.process_time() - started < 5
