"""Kiểm tra model giả dùng kịch bản công cụ được chỉ định."""

import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from aegisflow.context.config import Condition, load_context_config
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.conftest import REGISTRY
from tests.runtime import stub_model
from tests.runtime.routed_lab import Selective, drive, make_lab, prepare_routed, session_root  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401


def test_stub_calls_override_default(monkeypatch):
    monkeypatch.setenv("CALLS", json.dumps([["write_file", {"path": "x", "content": "y"}]]))
    monkeypatch.setattr(stub_model, "TURN", 0)
    body = json.dumps({"tools": [{"name": "mcp__broker__write_file"}]}).encode()
    handler = cast(Any, object.__new__(stub_model.Handler))
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.headers = {"Content-Length": str(len(body))}
    handler.path = "/messages"
    handler.send_response = lambda *_: None
    handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    monkeypatch.setattr(stub_model, "Path", lambda _: _Requests())
    handler.do_POST()
    message = json.loads(handler.wfile.getvalue())
    assert message["content"][0]["name"] == "mcp__broker__write_file"
    assert message["content"][0]["input"] == {"path": "x", "content": "y"}


def test_stub_empty_calls_end_turn(monkeypatch):
    monkeypatch.setenv("CALLS", "[]")
    monkeypatch.setattr(stub_model, "TURN", 0)
    body = json.dumps({"tools": [{"name": "mcp__broker__read_file"}]}).encode()
    handler = cast(Any, object.__new__(stub_model.Handler))
    handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
    handler.headers = {"Content-Length": str(len(body))}
    handler.path = "/messages"
    handler.send_response = lambda *_: None
    handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    monkeypatch.setattr(stub_model, "Path", lambda _: _Requests())
    handler.do_POST()
    assert json.loads(handler.wfile.getvalue())["stop_reason"] == "end_turn"


class _Requests:
    def open(self, *_args, **_kwargs):
        return io.StringIO()


def test_selective_routes_only_selected_stages(tmp_path):
    chosen, other = tuple(REGISTRY.stages)[:2]
    calls = []

    class Adapter:
        def __init__(self, name):
            self.name = name

        def run(self, stage, output, stop):
            calls.append(self.name)
            return self.name

    routed = Selective(Adapter("routed"), Adapter("fake"), frozenset({chosen}))
    assert routed.run(SimpleNamespace(stage_id=chosen), tmp_path, lambda: False) == "routed"
    assert routed.run(SimpleNamespace(stage_id=other), tmp_path, lambda: False) == "fake"
    assert calls == ["routed", "fake"]


@pytest.mark.parametrize("path", ["README.md", "src/planner.ts"])
def test_routed_worker_real_cli_scope(
    path,
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
):
    ctx = prepare_routed(member_project, bind_repository, engine, session_root, monkeypatch, docker, make_lab)
    lab, root, sha, project, git = ctx.lab, ctx.root, ctx.sha, ctx.project, ctx.git
    calls = [
        ["write_file", {"path": path, "content": "new text\n"}],
        [
            "submit_output",
            {
                "name": "handoff",
                "content": json.dumps({"decisions": [], "open_questions": [], "tests_added": []}),
            },
        ],
    ]
    lab.stub(CALLS=json.dumps(calls))
    store, routed, stage_ids = ctx.store, ctx.routed, ctx.stage_ids
    _, run = drive(
        client,
        signed_in,
        engine,
        store,
        project,
        lambda row: row.stage_id in stage_ids and row.status in ("succeeded", "failed"),
        Selective(routed, FakeAdapter(REGISTRY), stage_ids),
    )
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).first()
        assert attempt is not None
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.attempt_id == attempt.id)).all()
        manifest = conn.execute(
            select(t.context_manifest).where(t.context_manifest.c.attempt_id == attempt.id)
        ).first()
        outputs = conn.execute(select(t.tool_output).where(t.tool_output.c.attempt_id == attempt.id)).all()
        funds = conn.execute(
            select(t.reservation).where(
                t.reservation.c.attempt_id == attempt.id, t.reservation.c.parent_id.is_(None)
            )
        ).one()
    if path == "README.md":
        assert run.status == "succeeded"
        assert manifest is not None and manifest.status == "compiled"
        assert outputs
        for output in outputs:
            with store.open(output.sha256) as blob:
                assert hashlib.sha256(blob.read()).hexdigest() == output.sha256
        diff = next(item for item in artifacts if item.kind == "diff")
        handoff = next(item for item in artifacts if item.kind == "handoff")
        with store.open(handoff.blob_sha256) as blob:
            assert tuple(json.load(blob)["changed_files"]) == ("README.md",)
        clone = session_root / "clone"
        git("clone", "-q", "--no-local", str(root), str(clone), cwd=session_root)
        git("checkout", "-q", sha, cwd=clone)
        with store.open(diff.blob_sha256) as blob:
            patch = session_root / "change.patch"
            patch.write_bytes(blob.read())
        git("apply", "--check", "-p1", str(patch), cwd=clone)
        git("apply", "-p1", str(patch), cwd=clone)
        assert git("diff", "--name-only", cwd=clone) == "README.md"
        assert (clone / "README.md").read_text() == "new text\n"
        calls_seen = [json.loads(line) for line in (lab.root / "requests.jsonl").read_text().splitlines()]
        assert (funds.status, funds.spent_tokens) == (
            "settled",
            48 * sum(call["main"] for call in calls_seen),
        )
    else:
        assert run.status == "failed" and attempt.error_kind == "scope_violation"
        assert not {"diff", "handoff"} & {item.kind for item in artifacts}
    for kind in ("container", "volume", "network"):
        assert docker.owned(kind, attempt=attempt.id) == ()
    assert not list(session_root.glob("aegisflow-stage-*"))


def test_conflicting_imported_rules_block_before_runtime(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
):
    ctx = prepare_routed(
        member_project,
        bind_repository,
        engine,
        session_root,
        monkeypatch,
        docker,
        make_lab,
        files={
            "AGENTS.md": "@src/shared.md\n```aegisflow\nmode: root\n```\n",
            "src/shared.md": "```aegisflow\nmode: imported\n```\n",
        },
    )
    ctx.lab.stub(CALLS="[]")
    calls = []
    original = docker.run

    def recorded(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", recorded)
    _, run = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id in ctx.stage_ids and row.status in ("succeeded", "failed", "queued"),
        Selective(ctx.routed, FakeAdapter(REGISTRY), ctx.stage_ids),
    )
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
        funds = conn.execute(
            select(t.reservation).where(
                t.reservation.c.attempt_id == attempt.id, t.reservation.c.parent_id.is_(None)
            )
        ).one()
    assert attempt.error_kind == "artifact_invalid"
    assert not (ctx.lab.root / "requests.jsonl").exists() or not (ctx.lab.root / "requests.jsonl").read_text()
    assert not any(attempt.id in repr(call) for call in calls)
    assert funds.status == "settled" and funds.spent_tokens == 0
    for kind in ("container", "volume", "network"):
        assert docker.owned(kind, attempt=attempt.id) == ()


def test_repository_skill_uses_committed_content(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    session_root,  # noqa: F811
    monkeypatch,
    docker,
    image,
    make_lab,  # noqa: F811
):
    config = load_context_config(Path.cwd(), REGISTRY, {})
    skill = config.skills[0]
    name = f".claude/skills/{skill.function}/SKILL.md"
    committed = "---\ndescription: Local skill\n---\nCommitted guide\n"
    changed = "Changed working copy\n"
    ctx = prepare_routed(
        member_project,
        bind_repository,
        engine,
        session_root,
        monkeypatch,
        docker,
        make_lab,
        files={name: committed},
    )
    stage = next(iter(ctx.stage_ids))
    skill = skill.model_copy(update={"stages": (stage,), "when": {stage: Condition()}})
    ctx.routed.config = config.model_copy(update={"skills": (skill,)})
    calls = [
        ["read_file", {"path": f"/skills/{skill.function}/SKILL.md"}],
        ["write_file", {"path": "README.md", "content": "new text\n"}],
        [
            "submit_output",
            {
                "name": "handoff",
                "content": json.dumps({"decisions": [], "open_questions": [], "tests_added": []}),
            },
        ],
    ]
    ctx.lab.stub(CALLS=json.dumps(calls))
    _, run = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id in ctx.stage_ids and row.status in ("succeeded", "failed"),
        Selective(ctx.routed, FakeAdapter(REGISTRY), ctx.stage_ids),
        on_created=lambda: (ctx.root / name).write_text(changed),
    )
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
        outputs = conn.execute(select(t.tool_output).where(t.tool_output.c.attempt_id == attempt.id)).all()
    assert run.status == "succeeded"
    blobs = []
    for output in outputs:
        with ctx.store.open(output.sha256) as blob:
            blobs.append(blob.read())
    assert any(committed.encode() in blob and changed.encode() not in blob for blob in blobs)


def test_routed_account_selection_config(engine, db):
    from sqlalchemy import insert

    from tests.runtime.routed_lab import configure_selection

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="selection-test", provider="anthropic", label="test", status="active"
            )
        )
    policy = configure_selection(engine, (("claude", "selection-test"),))
    assert policy.select_accounts
    assert {(cli, tier): model for cli, tier, model in policy.model_defaults if cli == "claude"} == {
        ("claude", "cheap"): "claude-sonnet-4-6",
        ("claude", "strong"): "claude-sonnet-4-6",
    }
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_account_model)).one()
    assert (row.account_id, row.model, row.status) == ("selection-test", "claude-sonnet-4-6", "available")
