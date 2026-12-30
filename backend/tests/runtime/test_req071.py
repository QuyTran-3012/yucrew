"""Kiểm tra rule bắt buộc trong luồng REQ-071."""

import hashlib
import json
import os
import re
import subprocess

from sqlalchemy import select

from aegisflow.admin.runtime import revoke_account
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.outputs import adapter_outputs
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.conftest import REGISTRY
from tests.runtime.routed_lab import Selective, drive, make_lab, prepare_routed, session_root  # noqa: F401
from tests.usage.test_worker_budget import model_case  # noqa: F401


def test_req071_missing_mandatory_import_blocks_before_container(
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
        session_root,  # noqa: F811
        monkeypatch,
        docker,
        make_lab,  # noqa: F811
        files={
            "AGENTS.md": "@missing-rule.md\n",
            "src/planner.test.ts": "test('plan', () => {});\n",
            "src/Widget.tsx": "export const Widget = () => <div />;\n",
        },
    )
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
        manifest = conn.execute(
            select(t.context_manifest).where(t.context_manifest.c.attempt_id == attempt.id)
        ).one()
    assert attempt.error_kind == "artifact_invalid"
    assert manifest.status == "blocked"
    assert not any(attempt.id in repr(call) for call in calls)
    assert not (ctx.lab.root / "requests.jsonl").exists()
    for kind in ("container", "volume", "network"):
        assert docker.owned(kind, attempt=attempt.id) == ()


def test_req071_pack_uses_pinned_commit(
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
        session_root,  # noqa: F811
        monkeypatch,
        docker,
        make_lab,  # noqa: F811
        files={
            "src/planner.test.ts": "test('plan', () => {});\n",
            "src/Widget.tsx": "export const Widget = () => <div />;\n",
        },
    )
    stages = frozenset(
        name
        for name, stage in REGISTRY.stages.items()
        if "context_pack" in adapter_outputs(stage, "small-change")
    )
    assert stages
    _, run = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id in stages and row.status in ("succeeded", "failed"),
        Selective(ctx.routed, FakeAdapter(REGISTRY), stages),
        on_created=lambda: (ctx.root / "src/planner.ts").write_text("changed after pin\n"),
    )
    assert run.status == "succeeded"
    with engine.connect() as conn:
        artifact = conn.execute(
            select(t.artifact).where(t.artifact.c.stage_run_id == run.id, t.artifact.c.kind == "context_pack")
        ).one()
    with ctx.store.open(artifact.blob_sha256) as blob:
        pack = json.load(blob)
    assert pack["base_sha"] == ctx.sha


def test_req071_implement_manifest_without_react_skill(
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
        session_root,  # noqa: F811
        monkeypatch,
        docker,
        make_lab,  # noqa: F811
        files={
            "src/planner.test.ts": "test('plan', () => {});\n",
            "src/Widget.tsx": "export const Widget = () => <div />;\n",
        },
    )
    ctx.lab.stub(
        CALLS=json.dumps(
            [
                ["write_file", {"path": "README.md", "content": "updated\n"}],
                [
                    "submit_output",
                    {
                        "name": "handoff",
                        "content": json.dumps({"decisions": [], "open_questions": [], "tests_added": []}),
                    },
                ],
            ]
        )
    )
    _, run = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id in ctx.stage_ids and row.status in ("succeeded", "failed"),
        Selective(ctx.routed, FakeAdapter(REGISTRY), ctx.stage_ids),
    )
    assert run.status == "succeeded"
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
        manifest = conn.execute(
            select(t.context_manifest).where(t.context_manifest.c.attempt_id == attempt.id)
        ).one()
    assert manifest.status == "compiled"
    assert manifest.base_sha == ctx.sha
    assert not any("react" in skill["id"].lower() for skill in manifest.manifest["skills"])


def _repair_lab(member_project, bind_repository, engine, root, monkeypatch, docker, lab_factory):
    ctx = prepare_routed(member_project, bind_repository, engine, root, monkeypatch, docker, lab_factory)
    submit = [
        "submit_output",
        {
            "name": "handoff",
            "content": json.dumps({"decisions": [], "open_questions": [], "tests_added": []}),
        },
    ]
    # Lượt sửa phải nộp bản khác lượt đầu, nếu không bị dừng vì không đổi gì.
    first, repair = (
        ["write_file", {"path": "README.md", "content": text}] for text in ("updated\n", "repaired\n")
    )
    calls = [first, submit, None, repair, submit]
    ctx.lab.stub(CALLS=json.dumps(calls), REPEAT_CALLS="1")
    return ctx


def test_req071_repair_adds_only_failure_reports(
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
    ctx = _repair_lab(member_project, bind_repository, engine, session_root, monkeypatch, docker, make_lab)
    prompts = []
    original = ctx.routed.build

    def build(**kwargs):
        prompts.append(kwargs["prompt"](None))
        return original(**kwargs)

    monkeypatch.setattr(ctx.routed, "build", build)
    fake = FakeAdapter(REGISTRY, script={("verify", "TASK-001", 1): "report"})
    request, run = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id == "implement" and row.run_no == 2 and row.status == "succeeded",
        Selective(ctx.routed, fake, frozenset({"implement"})),
    )
    assert run.status == "succeeded"
    assert len(prompts) == 2
    if not prompts[1].startswith(prompts[0]):
        raise AssertionError("repair_prefix_changed")
    names = re.findall(r"<<<DATA name=([^ ]+) sha256=", prompts[1][len(prompts[0]) :])
    assert "repair/verify" in names
    assert set(names) <= {"repair/verify", "repair/diff"}
    with engine.connect() as conn:
        manifests = conn.execute(
            select(t.context_manifest)
            .join(t.attempt, t.attempt.c.id == t.context_manifest.c.attempt_id)
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(t.stage_run.c.request_id == request.id, t.stage_run.c.stage_id == "implement")
            .order_by(t.stage_run.c.run_no)
        ).all()
    assert len(manifests) == 2
    assert all(item.status == "compiled" and item.base_sha == ctx.sha for item in manifests)
    rules = [item.manifest["rules"] for item in manifests]
    assert rules[0] and rules[0] == rules[1]
    for group in rules:
        for rule in group:
            result = subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", "show", f"{ctx.sha}:{rule['path']}"],
                cwd=ctx.root,
                env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null"),
                timeout=15,
                check=True,
                capture_output=True,
            )
            lines = result.stdout.splitlines(keepends=True)
            content = b"".join(lines[rule["start"] - 1 : rule["end"]])
            assert hashlib.sha256(content).hexdigest() == rule["sha256"]


def test_req071_revoked_account_never_reaches_the_model(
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
    ctx = _repair_lab(member_project, bind_repository, engine, session_root, monkeypatch, docker, make_lab)
    fake = FakeAdapter(REGISTRY, script={("verify", "TASK-001", 1): "report"})
    seen = []

    def revoke_after_verify():
        with engine.connect() as conn:
            verified = conn.execute(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.project_id == ctx.project,
                    t.stage_run.c.stage_id == "verify",
                    t.stage_run.c.run_no == 1,
                    t.stage_run.c.status == "failed",
                )
            ).first()
        if verified is not None and not seen:
            seen.append(len((ctx.lab.root / "requests.jsonl").read_text().splitlines()))
            revoke_account(engine, ctx.lab.data, ctx.lab.account)

    request, second = drive(
        client,
        signed_in,
        engine,
        ctx.store,
        ctx.project,
        lambda row: row.stage_id == "implement" and row.run_no == 2 and row.status == "cancelled",
        Selective(ctx.routed, fake, frozenset({"implement"})),
        on_job_done=revoke_after_verify,
    )
    assert len(seen) == 1
    assert len((ctx.lab.root / "requests.jsonl").read_text().splitlines()) == seen[0]
    with engine.connect() as conn:
        attempts = conn.execute(
            select(
                t.attempt,
                t.stage_run.c.run_no,
                t.stage_run.c.stage_id,
                t.stage_run.c.seq,
                t.stage_run.c.status.label("run_status"),
            )
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(t.stage_run.c.request_id == request.id)
            .order_by(t.stage_run.c.seq)
        ).all()
        first = next(a for a in attempts if a.stage_id == "implement" and a.run_no == 1)
        second_attempts = [a for a in attempts if a.stage_run_id == second.id]
        request_row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.request_id == request.id)).all()
    assert first.run_status == "succeeded"
    assert second.status == "cancelled"
    assert (request_row.status, request_row.blocked_reason) == ("blocked", "no_account")
    assert not second_attempts
    first_ids = {a.id for a in artifacts if a.attempt_id == first.id}
    assert first_ids
    # Lượt verify đang chạy đã nhận đầu vào trước khi thu hồi; chỉ các lượt tạo sau đó mới phải sạch.
    during = next(a for a in attempts if a.stage_id == "verify" and a.run_no == 1)
    after = [a for a in attempts if a.seq > during.seq]
    assert not [a.stage_id for a in after if first_ids.intersection(a.input_artifact_ids)]
