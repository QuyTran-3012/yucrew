"""Kiểm tra đổi base với Git và dữ liệu phê duyệt thật."""

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.delivery.carryover import assess_base
from aegisflow.orchestration.base_change import apply_base_change
from tests.orchestration.base_fixtures import NOW, build_base_case, commit
from tests.orchestration.conftest import REGISTRY


@pytest.fixture
def case(engine, db, tmp_path, make_project, seed_gate, add_gate, owner):
    return build_base_case(engine, tmp_path, make_project, seed_gate, add_gate, owner)


def change(case, new, *, refactor_ui=False):
    impact = case.impact()
    assert impact is not None
    with case.engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.seeded.request_id)).one()
    decision = assess_base(
        case.repo,
        request.base_sha,
        new,
        impact=impact,
        refactor_ui=refactor_ui,
        checkpoints=(case.checkpoint,),
        message="test",
        at=NOW,
    )
    with case.engine.begin() as conn:
        assert apply_base_change(
            conn,
            REGISTRY,
            request.id,
            from_base=request.base_sha,
            to_base=new,
            decision=decision,
            assessed=request,
            plan_version=1,
            now=NOW,
        )
    return decision


@pytest.mark.parametrize(
    ("changes", "ui", "outcome"),
    [
        ({"outside.txt": "changed\n"}, False, "carry"),
        ({"src/app.py": "changed\n"}, False, "replan"),
        ({"package-lock.json": "{}\n"}, False, "replan"),
        ({"README.md": "changed\n"}, False, "replan"),
        ({"src/app.py": None, "renamed.py": "print(1)\n"}, False, "replan"),
        ({"outside.txt": None, "src/renamed.txt": "old\n"}, False, "replan"),
    ],
)
def test_real_git_base_decisions(case, changes, ui, outcome):
    with case.engine.connect() as conn:
        operations = conn.execute(select(t.external_operation).order_by(t.external_operation.c.id)).all()
    if "README.md" in changes:
        assert "README.md" in case.impact().read
    new = commit(case.repo, case.base, changes)
    assert change(case, new, refactor_ui=ui).outcome == outcome
    with case.engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.seeded.request_id)).one()
        approval = conn.execute(select(t.approval).where(t.approval.c.gate == "plan")).one()
        assert (
            conn.execute(select(t.external_operation).order_by(t.external_operation.c.id)).all() == operations
        )
        old_gate = conn.execute(select(t.stage_run).where(t.stage_run.c.id == case.seeded.gate_run_id)).one()
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id, t.stage_run.c.status == "queued"
            )
        ).all()
    assert old_gate.status != "waiting_approval"
    assert request.base_sha == new
    assert len(runs) == 1
    if outcome == "replan":
        assert request.status == "planning" and not approval.active
        assert runs[0].stage_id == REGISTRY.workflows[case.workflow].planning[0]
    else:
        assert request.status == "running" and approval.active
        assert runs[0].stage_id == REGISTRY.workflows[case.workflow].final.stages[0]
        assert runs[0].reason != "superseded"


def test_rewritten_history_blocks_and_preserves_base(case):
    other = commit(case.repo, case.initial, {"outside.txt": "new\n"})
    assert change(case, other).outcome == "stale"
    with case.engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.seeded.request_id)).one()
    assert request.base_sha == case.base and request.status == "blocked"


def test_two_carries_keep_all_older_bases(case):
    first = commit(case.repo, case.base, {"outside.txt": "one\n"})
    assert change(case, first).outcome == "carry"
    with case.engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.request_id == case.seeded.request_id, t.stage_run.c.status == "queued")
            .values(status="succeeded")
        )
        conn.execute(
            update(t.request).where(t.request.c.id == case.seeded.request_id).values(status="pr_open")
        )
    second = commit(case.repo, first, {"outside.txt": "two\n"})
    assert change(case, second).outcome == "carry"
    with case.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.approval_carryover)) == 2
        assert set(carried_bases(conn, case.seeded.project_id, case.seeded.request_id)) == {case.base, first}
    assert case.impact() is not None


@pytest.mark.parametrize("missing", ["pack", "manifest"])
def test_base_impact_requires_pack_and_manifest(
    engine, db, tmp_path, make_project, seed_gate, add_gate, owner, missing
):
    case = build_base_case(
        engine,
        tmp_path,
        make_project,
        seed_gate,
        add_gate,
        owner,
        include_pack=missing != "pack",
        include_manifest=missing != "manifest",
    )
    assert case.impact() is None


def test_refactor_with_ui_replans(engine, db, tmp_path, make_project, seed_gate, add_gate, owner):
    case = build_base_case(engine, tmp_path, make_project, seed_gate, add_gate, owner, workflow="refactor")
    new = commit(case.repo, case.base, {"outside.txt": "changed\n"})
    assert change(case, new, refactor_ui=True).outcome == "replan"
    with engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.seeded.request_id)).one()
    assert request.status == "planning"


def test_bugfix_carry_restarts_reproduction(engine, db, tmp_path, make_project, seed_gate, add_gate, owner):
    case = build_base_case(engine, tmp_path, make_project, seed_gate, add_gate, owner, workflow="bugfix")
    new = commit(case.repo, case.base, {"outside.txt": "changed\n"})
    assert change(case, new).outcome == "carry"
    with engine.connect() as conn:
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == case.seeded.request_id, t.stage_run.c.status == "queued"
            )
        ).all()
    assert len(runs) == 1
    assert runs[0].stage_id == REGISTRY.workflows["bugfix"].after_plan[0]


@pytest.mark.parametrize("obstacle", ["running", "merge", "close_pr"])
def test_refusal_preserves_request_and_events(case, obstacle):
    new = commit(case.repo, case.base, {"outside.txt": "changed\n"})
    impact = case.impact()
    assert impact is not None
    decision = assess_base(
        case.repo,
        case.base,
        new,
        impact=impact,
        refactor_ui=False,
        checkpoints=(case.checkpoint,),
        message="test",
        at=NOW,
    )
    with case.engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case.seeded.request_id)).one()
        if obstacle == "running":
            conn.execute(
                insert(t.stage_run).values(
                    project_id=request.project_id,
                    request_id=request.id,
                    id="running",
                    stage_id=REGISTRY.workflows[case.workflow].final.stages[0],
                    scope="request",
                    revision=1,
                    status="running",
                )
            )
        else:
            conn.execute(
                insert(t.external_operation).values(
                    project_id=request.project_id,
                    request_id=request.id,
                    id="open",
                    kind=obstacle,
                    status="intended",
                )
            )
        before = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        count = conn.scalar(select(func.count()).select_from(t.event))
        assert not apply_base_change(
            conn,
            REGISTRY,
            request.id,
            from_base=case.base,
            to_base=new,
            decision=decision,
            assessed=request,
            plan_version=1,
            now=NOW,
        )
        assert conn.execute(select(t.request).where(t.request.c.id == request.id)).one() == before
        assert conn.scalar(select(func.count()).select_from(t.event)) == count


def test_old_pr_gate_cannot_be_approved_via_api(
    engine, db, tmp_path, member_project, seed_gate, add_gate, owner, client, signed_in
):
    from tests.api.test_decisions import decide

    case = build_base_case(engine, tmp_path, member_project, seed_gate, add_gate, owner)
    new = commit(case.repo, case.base, {"outside.txt": "changed\n"})
    assert change(case, new).outcome == "carry"
    response = decide(client, signed_in, case.seeded)
    assert response.status_code == 412
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.approval).where(t.approval.c.gate == "pr")) == 0
