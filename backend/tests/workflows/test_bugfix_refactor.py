import hashlib

from sqlalchemy import select

from aegisflow.context.source_tree import SourceTree
from aegisflow.db import tables as t
from aegisflow.runtime.checkout import checkout
from tests.delivery.test_base_follow import decide, gate
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_routed_adapter import HANDOFF, PLAN
from tests.workflows.test_to_merge import merge, setup_lab, verify, watch

REPRO = (
    "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
    "import { listNotes } from '../src/list-notes.mjs';\n"
    "import seed from '../data/seed.json' with { type: 'json' };\n"
    "test('wrong-limit', () => assert.equal(listNotes(seed, {}).items.length, 50));\n"
)


def configure(lab, *, workflow, forbidden=False):
    task = dict(
        PLAN["tasks"][0],
        key="TASK-001",
        allowed_files=[
            "src/list-notes.mjs",
            "test/repro.test.mjs" if workflow == "bugfix" else "test/list-notes.test.mjs",
        ],
    )
    lab.script["plan"] = lambda data, work: dict(tasks=[task], required_suites=["node-test"])
    if workflow == "bugfix":

        def repro(data, work):
            (work / "test/repro.test.mjs").write_text(REPRO)
            return dict(
                test_id="test::wrong-limit",
                file="test/repro.test.mjs",
                command="node-test",
                exit_code=1,
                failure_signature="claim",
                output_tail="claim",
                failed_before_fix=True,
            )

        lab.script["repro"] = repro

    def handoff(data, work):
        path = work / "src/list-notes.mjs"
        content = path.read_text()
        path.write_text(
            content.replace("25", "50")
            if workflow == "bugfix"
            else content.replace("const requestedLimit =", "const requestedLimit  =")
        )
        if forbidden:
            path = work / ("test/repro.test.mjs" if workflow == "bugfix" else "test/list-notes.test.mjs")
            path.write_text(path.read_text() + "\n// changed\n")
        return HANDOFF

    lab.script["handoff"] = handoff


def stages(lab, request):
    with lab.engine.connect() as conn:
        return conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request.id)).all()


def complete(lab, request):
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    assert merge(lab)()
    verify(lab, request)
    assert lab.github.merges == [1] and lab.github.creates == 1


def test_bugfix_reaches_a_verified_merge(small_lab, app):
    lab = setup_lab(small_lab, app)
    configure(lab, workflow="bugfix")
    request = lab.run(workflow="bugfix")
    runs = stages(lab, request)
    repro = next(s for s in runs if s.stage_id == REGISTRY.workflows["bugfix"].after_plan[0])
    assert repro.status == "succeeded", (
        request.status,
        request.cursor,
        [(s.stage_id, s.status, s.reason) for s in runs],
    )
    implement = next(s for s in runs if s.stage_id == REGISTRY.workflows[request.workflow].per_task[0])
    assert repro.step_index < implement.step_index and implement.status == "succeeded"
    complete(lab, request)
    with lab.engine.connect() as conn:
        accepted = conn.execute(
            select(t.artifact.c.content).where(
                t.artifact.c.request_id == request.id, t.artifact.c.kind == "repro"
            )
        ).scalar_one()
    target = lab.root / "merged-tree"
    target.mkdir()
    checkout(SourceTree(lab.remote, lab.git(lab.remote, "rev-parse", "main")), target)
    actual = (target / "test/repro.test.mjs").read_bytes()
    assert actual == REPRO.encode()
    assert hashlib.sha256(actual).hexdigest() == accepted["test_sha256"]
    assert "? 50 :" in lab.git(lab.remote, "show", "main:src/list-notes.mjs")
    assert set(lab.git(lab.remote, "diff", "--name-only", lab.base, "main").splitlines()) == {
        "src/list-notes.mjs",
        "test/repro.test.mjs",
    }


def test_bugfix_cannot_change_the_locked_test(small_lab, app):
    lab = setup_lab(small_lab, app)
    configure(lab, workflow="bugfix", forbidden=True)
    request = lab.run(workflow="bugfix")
    assert any(
        s.stage_id == REGISTRY.workflows["bugfix"].after_plan[0] and s.status == "succeeded"
        for s in stages(lab, request)
    )
    attempts = [
        s for s in stages(lab, request) if s.stage_id == REGISTRY.workflows[request.workflow].per_task[0]
    ]
    assert attempts and all(s.status != "succeeded" for s in attempts)
    with lab.engine.connect() as conn:
        errors = conn.scalars(
            select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id.in_([s.id for s in attempts]))
        ).all()
    assert "scope_violation" in errors
    assert lab.github.creates == 0 and not lab.pushes
    assert lab.git(lab.remote, "rev-parse", "main") == lab.base


def test_refactor_reaches_a_verified_merge(small_lab, app):
    lab = setup_lab(small_lab, app)
    configure(lab, workflow="refactor")
    request = lab.run(workflow="refactor")
    runs = stages(lab, request)
    design = next(s for s in runs if s.stage_id == "system_design")
    assert (design.status, design.reason) == ("skipped", "condition false: request.needs_system_design")
    assert not any(s.stage_id == REGISTRY.workflows["bugfix"].after_plan[0] for s in runs)
    complete(lab, request)
    assert "const requestedLimit  =" in lab.git(lab.remote, "show", "main:src/list-notes.mjs")
    assert lab.git(lab.remote, "diff", "--name-only", lab.base, "main") == "src/list-notes.mjs"


def test_refactor_cannot_change_existing_test(small_lab, app):
    lab = setup_lab(small_lab, app)
    configure(lab, workflow="refactor", forbidden=True)
    request = lab.run(workflow="refactor")
    attempts = [
        s for s in stages(lab, request) if s.stage_id == REGISTRY.workflows[request.workflow].per_task[0]
    ]
    assert attempts and all(s.status != "succeeded" for s in attempts)
    with lab.engine.connect() as conn:
        errors = conn.scalars(
            select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id.in_([s.id for s in attempts]))
        ).all()
    assert "scope_violation" in errors
    assert lab.github.creates == 0 and not lab.pushes
    assert lab.git(lab.remote, "rev-parse", "main") == lab.base
