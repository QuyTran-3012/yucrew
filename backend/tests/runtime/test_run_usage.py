from pathlib import Path

import pytest

from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.run_usage import read_run_usage, usage_records
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter

FIXTURES = Path(__file__).parents[1] / "fixtures/usage/claude-2.1.332"
VERSION = "claude/2.1.332"


def prepare(root, name):
    state = root / "state"
    state.mkdir(parents=True)
    projects = root / "home/config/projects/a"
    projects.mkdir(parents=True)
    (projects / "session.jsonl").write_bytes((FIXTURES / f"{name}.session.jsonl").read_bytes())
    writer = SpoolWriter(state / "run.spool", SpoolHeader("attempt", 1, 1, "controller"), max_bytes=1000000)
    data = (FIXTURES / f"{name}.stdout.jsonl").read_bytes()
    writer.append("stdout", data[:17])
    writer.append("stdout", data[17:])
    return projects


@pytest.mark.parametrize("name,complete", [("ok", True), ("sigint", False), ("sigkill", False)])
def test_fixture_usage_and_stable_records(tmp_path, name, complete):
    prepare(tmp_path, name)
    usage = read_run_usage(tmp_path, adapter_version=VERSION)
    assert usage.complete is complete
    records = usage_records(usage)
    assert all(record.counter_mode == "final" for record in records)
    assert records == usage_records(read_run_usage(tmp_path, adapter_version=VERSION))
    assert sum(r.tokens_total or 0 for r in records) == (516 if complete else 172)


@pytest.mark.parametrize("damage", ["missing", "corrupt", "empty"])
def test_damaged_spool_keeps_session_usage(tmp_path, damage):
    prepare(tmp_path, "ok")
    spool = tmp_path / "state/run.spool"
    if damage == "missing":
        spool.unlink()
    else:
        spool.write_bytes(b"broken" if damage == "corrupt" else b"")
    usage = read_run_usage(tmp_path, adapter_version=VERSION)
    assert not usage.complete
    assert usage.samples


def test_symlink_session_ignored(tmp_path):
    projects = prepare(tmp_path, "sigint")
    before = read_run_usage(tmp_path, adapter_version=VERSION)
    (projects / "linked.jsonl").symlink_to(FIXTURES / "ok.session.jsonl")
    (projects / "linked-dir").symlink_to(FIXTURES, target_is_directory=True)
    assert read_run_usage(tmp_path, adapter_version=VERSION) == before


def test_result_without_identifiers_has_stable_key(tmp_path):
    import json

    prepare(tmp_path, "ok")
    spool = tmp_path / "state/run.spool"
    spool.unlink()
    writer = SpoolWriter(spool, SpoolHeader("attempt", 1, 1, "controller"), max_bytes=1000000)
    events = [json.loads(line) for line in (FIXTURES / "ok.stdout.jsonl").read_text().splitlines()]
    result = next(event for event in events if event.get("type") == "result")
    result.pop("session_id", None)
    result.pop("uuid", None)
    writer.append("stdout", (json.dumps(result) + "\n").encode())
    records = usage_records(read_run_usage(tmp_path, adapter_version=VERSION))
    assert all(record.counter_mode == "final" for record in records)
    assert records[0].adapter_call_key
    assert records == usage_records(read_run_usage(tmp_path, adapter_version=VERSION))


def test_codex_cached_tokens_are_part_of_the_input(tmp_path):
    """Mẫu thật của 0.171.0: input 312 gồm 66 đọc từ cache, output 84 gồm 24 suy luận."""
    (tmp_path / "state").mkdir()
    header = SpoolHeader("attempt", 1, 1, "controller")
    writer = SpoolWriter(tmp_path / "state/run.spool", header, max_bytes=1000000)
    writer.append("stdout", (FIXTURES.parent / "codex-0.171.0-ok.jsonl").read_bytes())
    usage = read_run_usage(tmp_path, adapter_version="codex/0.171.0", driver=driver_for("codex"))
    (record,) = usage_records(usage)
    assert usage.complete
    assert (record.input_total, record.input_uncached, record.cache_read) == (312, 246, 66)
    assert record.tokens_total == 396


def test_zero_refusal_requires_intact_spool(tmp_path):
    import json

    state = tmp_path / "state"
    state.mkdir()
    spool = state / "run.spool"
    writer = SpoolWriter(spool, SpoolHeader("attempt", 1, 1, "controller"), max_bytes=1000000)
    usage = dict.fromkeys(
        ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), 0
    )
    writer.append(
        "stdout", (json.dumps({"type": "result", "is_error": True, "usage": usage}) + "\n").encode()
    )
    assert read_run_usage(tmp_path, adapter_version=VERSION).complete
    with spool.open("ab") as file:
        file.write(b"\x00")
    assert not read_run_usage(tmp_path, adapter_version=VERSION).complete
