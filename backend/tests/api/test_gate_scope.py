"""Phạm vi CLI của cổng Plan và hai tab duyệt."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import JSON, delete, insert, literal, select, update

from aegisflow.api import decisions
from aegisflow.api.commands import Stale
from aegisflow.api.decisions import request_steps
from aegisflow.api.sessions import Actor
from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.schedule import schedule_next
from tests.api.test_decisions import decide, one, rows
from tests.api.test_requests import versioned as versioned
from tests.context.test_agent_versions import product as product


@pytest.fixture
def project(member_project, bind_repository):
    value = member_project("scope")
    bind_repository(value)
    return value


def profile(engine, cli, enabled=True):
    from tests.runtime.conftest import supported_cli_version

    with engine.begin() as conn:
        conn.execute(delete(t.runtime_profile).where(t.runtime_profile.c.id == f"{cli}-linux"))
        conn.execute(
            insert(t.runtime_profile).values(
                id=f"{cli}-linux",
                cli=cli,
                cli_version=supported_cli_version(cli),
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="enabled" if enabled else "disabled",
                report={},
                report_digest="b" * 64,
                certified_at=datetime.now(UTC),
                enabled_at=datetime.now(UTC) if enabled else None,
            )
        )


@pytest.fixture
def opened(engine, project, seed_gate, request):
    profile(engine, "claude", getattr(request, "param", True))
    seeded = seed_gate(project)
    registry = load_registry(Path(__file__).resolve().parents[3])
    with engine.begin() as conn:
        conn.execute(delete(t.gate).where(t.gate.c.gate_run_id == seeded.gate_run_id))
        conn.execute(delete(t.stage_run).where(t.stage_run.c.id == seeded.gate_run_id))
        current = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        index = next(
            i
            for i, step in enumerate(request_steps(conn, registry, current))
            if registry.stages[step.stage_id].kind == "gate"
        )
        conn.execute(update(t.request).where(t.request.c.id == current.id).values(cursor=index))
        current = conn.execute(select(t.request).where(t.request.c.id == current.id)).one()
        schedule_next(conn, current, registry=registry, now=datetime.now(UTC))
        gate = conn.execute(select(t.gate).where(t.gate.c.request_id == current.id)).one()
    return type(seeded)(project, seeded.request_id, gate.gate_run_id, "plan", gate.digest, seeded.task_ids)


def snapshot(engine):
    with engine.connect() as conn:
        return {
            table.name: conn.execute(select(table)).all()
            for table in (t.gate, t.request, t.stage_run, t.approval, t.event, t.outbox, t.idempotency_record)
        }


def test_two_tabs_scope_refresh_commits_without_decision(client, db, engine, signed_in, opened):
    initial = one(db, t.gate)
    assert initial.enabled_clis == ["claude"]
    assert initial.scope_plan_version == 1
    profile(engine, "codex")
    before = snapshot(engine)
    key = uuid.uuid4().hex
    response = decide(client, signed_in, opened, key=key)
    assert response.status_code == 412
    assert response.json()["current_revision"] == 2
    after = snapshot(engine)
    gate = one(db, t.gate)
    assert gate.revision == 2
    assert gate.enabled_clis == ["claude", "codex"]
    assert gate.scope_digest != initial.scope_digest
    assert {k: v for k, v in before.items() if k != "gate"} == {k: v for k, v in after.items() if k != "gate"}
    assert decide(client, signed_in, opened, key=key).status_code == 412
    assert snapshot(engine) == after
    view = client.get(f"/api/v1/projects/{opened.project_id}/snapshot").json()
    assert next(g for g in view["gates"] if g["gateRunId"] == opened.gate_run_id)["enabledClis"] == [
        "claude",
        "codex",
    ]
    assert decide(client, signed_in, opened, revision=2).status_code == 200
    assert len(rows(db, t.approval)) == 1
    approval = one(db, t.approval)
    for name in ("enabled_clis", "scope_digest", "config_version", "scope_plan_version"):
        assert approval._mapping[name] == one(db, t.gate)._mapping[name]


def test_ordinary_stale_changes_no_rows(client, engine, signed_in, opened):
    profile(engine, "codex")
    before = snapshot(engine)
    assert decide(client, signed_in, opened, digest="c" * 64).status_code == 412
    assert snapshot(engine) == before


@pytest.mark.parametrize("change", ["disabled", "legacy"])
def test_disabled_cli_and_legacy_scope_require_refresh(client, db, engine, signed_in, opened, change):
    if change == "disabled":
        profile(engine, "claude", False)
    else:
        with engine.begin() as conn:
            previous = dict(conn.execute(select(t.gate)).one()._mapping)
            conn.execute(delete(t.gate))
            conn.execute(
                insert(t.gate).values(
                    previous
                    | {
                        "enabled_clis": None,
                        "scope_digest": None,
                        "config_version": None,
                        "scope_plan_version": None,
                    }
                )
            )
    assert decide(client, signed_in, opened).status_code == 412
    gate = one(db, t.gate)
    assert gate.revision == 2
    assert gate.enabled_clis == ([] if change == "disabled" else ["claude"])
    assert rows(db, t.approval) == []
    assert decide(client, signed_in, opened, revision=2).status_code == 200


def test_request_changes_ignores_changed_clis(client, db, engine, signed_in, opened):
    profile(engine, "codex")
    assert decide(client, signed_in, opened, decision="request_changes", comment="Revise").status_code == 200
    assert one(db, t.gate).enabled_clis == ["claude"]
    assert one(db, t.approval).decision == "rejected"


def test_new_account_does_not_change_scope(client, db, engine, signed_in, opened):
    before = one(db, t.gate).scope_digest
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id=uuid.uuid4().hex, provider="anthropic", label="Fake", status="active"
            )
        )
    assert decide(client, signed_in, opened).status_code == 200
    assert one(db, t.gate).scope_digest == before


def test_scope_digest_is_complete_and_order_independent(db):
    from aegisflow.orchestration.cli_scope import gate_scope

    registry = load_registry(Path(__file__).resolve().parents[3])
    stage = registry.workflows["small-change"].per_task[0]
    skill = {"id": "skill", "stage": stage, "sha256": "a" * 64, "cli": "claude"}
    tasks = [{"key": "TASK-1", "skills": [skill]}, {"key": "TASK-2", "skills": [skill]}]

    def scope(items=tasks, clis=("claude", "codex"), version=1, digest="b" * 64, config=registry):
        row = db.execute(
            select(
                literal({"tasks": items}, type_=JSON).label("payload"),
                literal(version).label("version"),
                literal(digest).label("digest"),
            )
        ).one()
        return gate_scope(db, config, row, clis)["scope_digest"]

    original = scope()
    assert scope(list(reversed(tasks)), ("codex", "claude")) == original
    assert scope([task | {"skills": [skill | {"cli": "codex"}]} for task in tasks]) == original
    other = skill | {"id": "second"}
    assert scope([tasks[0] | {"skills": [skill, other]}]) == scope([tasks[0] | {"skills": [other, skill]}])
    assert scope([tasks[0]]) != original
    assert scope(clis=("claude",)) != original
    assert scope(version=2) != original
    assert scope(digest="c" * 64) != original
    assert scope(config=registry.model_copy(update={"digest": "d" * 64})) != original
    assert scope([tasks[0], {"key": "TASK-2", "skills": [skill | {"sha256": "e" * 64}]}]) != original
    assert (
        scope(
            [
                tasks[0],
                {
                    "key": "TASK-2",
                    "skills": [skill | {"stage": registry.workflows["small-change"].planning[0]}],
                },
            ]
        )
        != original
    )


def test_simultaneous_approvals_refresh_once(app, db, engine, owner, opened):
    profile(engine, "codex")
    barrier = threading.Barrier(2, timeout=10)

    def approve():
        with engine.begin() as conn:
            barrier.wait()
            return decisions.decide(
                conn,
                Actor(id=owner, kind="owner"),
                decisions.DecisionBody(
                    gateRunId=opened.gate_run_id,
                    gate=GateKind.PLAN,
                    revision=1,
                    digest=opened.digest,
                    decision="approve",
                ),
                registry=app.state.registry,
                settings=app.state.settings,
                project_id=opened.project_id,
                request_id=opened.request_id,
                if_match=etag_of(opened.gate_run_id, 1),
                now=datetime.now(UTC),
            )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(approve) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]
        commits = []
        for result in results:
            assert isinstance(result, Stale) and result.current_revision == 2
            commits.append(result.commit)
        assert sorted(commits) == [False, True]
    assert one(db, t.gate).revision == 2
    assert one(db, t.gate).enabled_clis == ["claude", "codex"]
    assert rows(db, t.approval) == []


@pytest.mark.parametrize("opened", [False], indirect=True)
def test_no_enabled_cli_keeps_simulation(client, db, signed_in, opened):
    assert one(db, t.gate).enabled_clis == []
    assert decide(client, signed_in, opened).status_code == 200


@pytest.mark.parametrize("field", ["skill", "version", "digest", "config"])
def test_changed_evidence_refreshes_scope(client, db, engine, signed_in, opened, field):
    with engine.begin() as conn:
        if field == "config":
            conn.execute(update(t.gate).values(config_version="f" * 64, revision=2))
        else:
            plan = conn.execute(select(t.plan)).one()
            values = {"version": 2} if field == "version" else {"digest": "f" * 64}
            if field == "skill":
                stage = (
                    load_registry(Path(__file__).resolve().parents[3]).workflows["small-change"].per_task[0]
                )
                payload = plan.payload
                payload["tasks"][0]["skills"] = [{"id": "skill", "stage": stage, "sha256": "f" * 64}]
                values = {"payload": payload}
            conn.execute(update(t.plan).values(**values))
    revision = 2 if field == "config" else 1
    assert decide(client, signed_in, opened, revision=revision).status_code == 412
    assert one(db, t.gate).revision == revision + 1
    assert rows(db, t.approval) == []


def test_blocked_before_scope_refresh_changes_no_rows(client, engine, signed_in, opened):
    profile(engine, "codex")
    with engine.begin() as conn:
        conn.execute(update(t.gate).values(blockers=["blocking_findings"]))
    before = snapshot(engine)
    assert decide(client, signed_in, opened).status_code == 422
    assert snapshot(engine) == before


def test_enabled_clis_require_matching_certified_profile(engine, db):
    from aegisflow.orchestration.cli_scope import enabled_clis

    profile(engine, "claude")
    profile(engine, "codex")
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_profile).where(t.runtime_profile.c.cli == "codex").values(enabled_at=None)
        )
        assert enabled_clis(conn, lock=True) == ("claude",)
        conn.execute(update(t.runtime_profile).where(t.runtime_profile.c.cli == "claude").values(cli="codex"))
        assert enabled_clis(conn) == ()


def test_plan_scope_uses_pinned_registry(client, signed_in, opened, versioned, engine, monkeypatch):
    from aegisflow.context import agent_versions as av
    from tests.context.test_agent_versions import row

    _, edited = versioned
    loaded = av.load(row(edited))
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id == opened.request_id).values(agent_version=edited.version)
        )
    seen = []
    original = decisions.gate_scope

    def capture(conn, registry, *args, **kwargs):
        seen.append(registry.digest)
        return original(conn, registry, *args, **kwargs)

    monkeypatch.setattr(decisions, "gate_scope", capture)
    response = decide(client, signed_in, opened)
    assert response.status_code == 412
    assert seen == [loaded.registry.digest]
    with engine.connect() as conn:
        gate = conn.execute(select(t.gate).where(t.gate.c.gate_run_id == opened.gate_run_id)).one()
        # Cùng giá trị mà worker ghi khi mở cổng, nếu không lần duyệt đầu luôn bị coi là cũ.
        assert gate.config_version == edited.version
