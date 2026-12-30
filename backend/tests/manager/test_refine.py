"""Bảng kiểm bảo toàn plan khi chia nhỏ task."""

import json

import pytest
from pydantic import ValidationError

from aegisflow.contracts.artifacts import Plan, PlanTask, Skill, TaskUi
from aegisflow.contracts.base import canonical_json, digest_of
from aegisflow.contracts.entities import TaskStatus
from aegisflow.manager.refine import Piece, Proposal, Refused, TaskState, TaskStates, propose, refine


def task(key="TASK-1", **changes):
    return PlanTask.model_validate(
        dict(
            key=key,
            title="Task",
            goal="Goal",
            allowed_files=("src/a.py", "src/b.py"),
            depends_on=(),
            tests=("pytest",),
            criteria=("AC-1", "AC-2"),
            touches_ui=False,
            touches_backend=True,
            risk="med",
            skills=(),
        )
        | changes
    )


def plan(*tasks):
    value = Plan(
        version=1,
        digest="0" * 64,
        base_sha="1" * 40,
        workflow="build",
        acceptance_digest="2" * 64,
        config_digest="3" * 64,
        tasks=tasks or (task(),),
        required_suites=("unit",),
        missing_skills=(),
    )
    return value.model_copy(update={"digest": digest_of(value, {"digest"})})


def pieces(**changes):
    base = dict(
        title="Piece",
        goal="Goal",
        allowed_files=("src/a.py",),
        depends_on=(),
        tests=("pytest",),
        criteria=("AC-1",),
        touches_ui=False,
        touches_backend=True,
        risk="med",
        skills=(),
    )
    return (
        Piece.model_validate(base | changes),
        Piece.model_validate(
            base
            | {
                "allowed_files": ("src/b.py",),
                "criteria": ("AC-2",),
                "depends_on": (0,),
            }
        ),
    )


def states(value, **changes):
    return TaskStates(
        tasks=tuple(
            TaskState(
                key=t.key, status=TaskStatus.FAILED if t.key == "TASK-1" else TaskStatus.PLANNED, depth=0
            )
            for t in value.tasks
        ),
        max_tasks=40,
    ).model_copy(update=changes)


def test_chain_and_preservation():
    value = plan(task("TASK-2"), task(depends_on=("TASK-2",)), task("TASK-3", depends_on=("TASK-1",)))
    before = canonical_json(value.model_dump(mode="json"))
    result = refine(
        value,
        "TASK-1",
        pieces(),
        states(
            value,
            tasks=states(value).tasks + (TaskState(key="TASK-99", status=TaskStatus.CANCELLED, depth=0),),
        ),
    )
    assert isinstance(result, Plan)
    assert tuple(t.key for t in result.tasks) == ("TASK-2", "TASK-100", "TASK-101", "TASK-3")
    assert result.tasks[1].depends_on == ("TASK-2",)
    assert result.tasks[2].depends_on == ("TASK-100",)
    assert result.tasks[3].depends_on == ("TASK-101",)
    assert result.tasks[0] == value.tasks[0]
    assert result.tasks[3].model_dump(exclude={"depends_on"}) == value.tasks[2].model_dump(
        exclude={"depends_on"}
    )
    assert result.model_dump(exclude={"tasks", "version", "digest"}) == value.model_dump(
        exclude={"tasks", "version", "digest"}
    )
    assert result.version == 2 and result.digest == digest_of(result, {"digest"})
    assert canonical_json(value.model_dump(mode="json")) == before


@pytest.mark.parametrize(
    "change,code",
    [
        ({"criteria": ()}, "criteria"),
        ({"criteria": ("AC-3",)}, "criteria"),
        ({"allowed_files": ("src/c.py",)}, "files"),
        ({"tests": ()}, "tests"),
        ({"risk": "low"}, "risk"),
        (
            {
                "skills": (
                    Skill(
                        id="extra", stage="code", reason="Extra", source="plan", cli="codex", sha256="4" * 64
                    ),
                )
            },
            "skills",
        ),
        ({"depends_on": (1,)}, "dependencies"),
        ({"depends_on": (2,)}, "dependencies"),
        ({"depends_on": (0,)}, "dependencies"),
        ({"touches_ui": True}, "ui"),
    ],
)
def test_rule_table(change, code):
    value = plan()
    # Bỏ kiểm cũ ở mảnh thứ hai để trường hợp tests thực sự mất lệnh.
    proposed = pieces(**change)
    if code == "tests":
        proposed = tuple(p.model_copy(update={"tests": ()}) for p in proposed)
    result = refine(value, "TASK-1", proposed, states(value))
    assert result == Refused(code=code)


@pytest.mark.parametrize("count", [0, 1, 5])
def test_count(count):
    value = plan()
    assert refine(value, "TASK-1", (pieces()[0],) * count, states(value)) == Refused(code="piece_count")


@pytest.mark.parametrize("status", ["completed", "running", "planned", "cancelled", "paused", "queued"])
def test_only_failed(status):
    value = plan()
    state = TaskState(key="TASK-1", status=status, depth=0)
    assert refine(value, "TASK-1", pieces(), states(value, tasks=(state,))) == Refused(code="task_state")


def test_missing_history_depth_and_limit():
    value = plan()
    assert refine(value, "TASK-9", pieces(), states(value)) == Refused(code="task_missing")
    assert refine(value, "TASK-1", pieces(), states(value, tasks=())) == Refused(code="task_state")
    assert refine(value, "TASK-1", pieces(), states(value, max_tasks=1)) == Refused(code="task_limit")
    for depth in (0, 1, 2):
        result = refine(
            value,
            "TASK-1",
            pieces(),
            states(value, tasks=(TaskState(key="TASK-1", status=TaskStatus.FAILED, depth=depth),)),
        )
        assert isinstance(result, Plan) if depth < 2 else result == Refused(code="depth")


def test_ui_copied_without_loss():
    ui = TaskUi(routes=("/",), states=("ready",), new_components=(), preview_files=())
    value = plan(task(touches_ui=True, ui=ui))
    result = refine(value, "TASK-1", pieces(touches_ui=True), states(value))
    assert isinstance(result, Plan) and result.tasks[0].ui == ui and result.tasks[1].ui is None
    assert refine(value, "TASK-1", pieces(), states(value)) == Refused(code="ui")


@pytest.mark.parametrize(
    "old,new,accepted",
    [
        (("src/**",), ("src/**", "src/a.py"), True),
        (("src/**",), ("src/**", "src/*.py"), True),
        (("app/**",), ("app/**", "app/[id]/page.tsx"), True),
        (("src/*.py", "src/a*"), ("src/*.py", "src/a*"), True),
        (("src/*.py",), ("src/*", "src/a.py"), False),
        (("src/?.py",), ("src/*.py", "src/a.py"), False),
        (("src/**",), ("src/a.py", "src/b.py"), False),
        (("app/[id]/page.tsx",), ("app/[id]/page.tsx", "app/[id]/page.tsx"), True),
    ],
)
def test_overlapping_patterns(old, new, accepted):
    value = plan(task(allowed_files=old))
    proposed = tuple(
        p.model_copy(update={"allowed_files": (path,)}) for p, path in zip(pieces(), new, strict=True)
    )
    result = refine(value, "TASK-1", proposed, states(value))
    assert isinstance(result, Plan) if accepted else result == Refused(code="files")


def test_successors_wait_for_all_leaves():
    value = plan(task(), task("TASK-2", depends_on=("TASK-1",)))
    proposed = tuple(p.model_copy(update={"depends_on": ()}) for p in pieces())
    result = refine(value, "TASK-1", proposed, states(value))
    assert isinstance(result, Plan)
    assert result.tasks[-1].depends_on == tuple(t.key for t in result.tasks[:-1])


@pytest.mark.parametrize("extra", ["key", "ui", "derived_from", "version"])
def test_strict_piece(extra):
    raw = pieces()[0].model_dump(mode="json") | {extra: "untrusted"}
    with pytest.raises(ValidationError):
        Piece.model_validate(raw)


def test_separate_question_retries_with_codes_and_masks():
    value = plan()
    calls = []

    def ask(system, messages):
        calls.append((system, messages))
        return "bad" if len(calls) == 1 else Proposal(pieces=pieces()).model_dump_json()

    result = propose(value, "TASK-1", states(value), ask)
    assert isinstance(result, Proposal) and len(calls) == 2
    assert "untrusted" in calls[0][0] and "approval" in calls[0][0]
    assert json.loads(calls[1][1][0]["content"])["failure_code"] == "proposal_invalid"
    assert "base_sha" not in calls[0][1][0]["content"]


@pytest.mark.parametrize(
    "answer", [None, "", "{}", '{"pieces":[],"extra":true}', '{"pieces":[],"pieces":[]}']
)
def test_proposal_invalid_twice(answer):
    value = plan()
    calls = []
    result = propose(value, "TASK-1", states(value), lambda *args: calls.append(1) or answer)
    assert isinstance(result, Refused) and len(calls) == 2


def test_semantic_refusal_is_retried():
    value = plan()
    calls = []
    result = propose(
        value,
        "TASK-1",
        states(value),
        lambda *args: calls.append(1) or Proposal(pieces=pieces(risk="low")).model_dump_json(),
    )
    assert result == Refused(code="risk") and len(calls) == 2


@pytest.mark.parametrize("count", [2, 3, 4])
def test_two_to_four_pieces(count):
    value = plan()
    proposed = pieces() + (pieces()[0],) * (count - 2)
    result = refine(value, "TASK-1", proposed, states(value))
    assert isinstance(result, Plan) and len(result.tasks) == count


def test_history_must_cover_plan_without_duplicates():
    value = plan(task(), task("TASK-2"))
    original = states(value)
    for history in (original.tasks[:1], original.tasks + original.tasks[:1]):
        assert refine(value, "TASK-1", pieces(), original.model_copy(update={"tasks": history})) == Refused(
            code="task_state"
        )


def test_proposal_masks_values_before_serializing():
    from aegisflow.manager.evidence import clean_evidence

    private = "sk-" + "proj-" + "A" * 80
    goal = 'Goal "quoted"\n' + private
    masked_before = private not in clean_evidence(goal)
    assert masked_before
    value = plan(task(goal=goal))
    calls = []
    result = propose(
        value,
        "TASK-1",
        states(value),
        lambda system, messages: calls.append(messages) or Proposal(pieces=pieces()).model_dump_json(),
    )
    assert isinstance(result, Proposal)
    content = calls[0][0]["content"]
    masked_after = private not in content
    assert masked_after
    same_goal = json.loads(content)["goal"] == clean_evidence(goal)
    assert same_goal


def test_prompt_budget_does_not_call_model():
    value = plan(task(tests=("large test " * 15000,)))
    calls = []
    assert propose(value, "TASK-1", states(value), lambda *args: calls.append(1)) == Refused(
        code="proposal_too_long"
    )
    assert not calls


@pytest.mark.parametrize("answer", ["NaN", "[", '"' + "a" * 65536 + '"', '"' + "ữ" * 33000 + '"'])
def test_bounded_parser(answer):
    value = plan()
    assert propose(value, "TASK-1", states(value), lambda *args: answer) == Refused(code="proposal_invalid")


def test_literal_file_cannot_be_lost():
    value = plan()
    proposed = tuple(p.model_copy(update={"allowed_files": ("src/a.py",)}) for p in pieces())
    assert refine(value, "TASK-1", proposed, states(value)) == Refused(code="files")


def test_two_refinements_then_refuse_third():
    value = plan()
    history = states(value)
    for depth in range(3):
        target = value.tasks[0]
        fragment = Piece.model_validate(
            target.model_dump(exclude={"key", "ui", "file_templates"}) | {"depends_on": ()}
        )
        result = refine(value, target.key, (fragment, fragment), history)
        if depth == 2:
            assert result == Refused(code="depth")
            break
        assert isinstance(result, Plan) and result.version == value.version + 1
        old_keys = {t.key for t in value.tasks}
        history = history.model_copy(
            update={
                "tasks": tuple(
                    state.model_copy(update={"status": TaskStatus.CANCELLED})
                    if state.key == target.key
                    else state
                    for state in history.tasks
                )
                + tuple(
                    TaskState(key=t.key, status=TaskStatus.FAILED, depth=depth + 1)
                    for t in result.tasks
                    if t.key not in old_keys
                )
            }
        )
        value = result


def test_one_extra_file_refused_while_all_original_files_remain():
    value = plan()
    proposed = pieces(allowed_files=("src/a.py", "src/extra.py"))
    assert refine(value, "TASK-1", proposed, states(value)) == Refused(code="files")


def test_proposal_masks_answer_values_before_plan_persistence():
    value = plan()
    private = "sk-" + "proj-" + "B" * 80
    proposed = pieces(goal='Goal "quoted"\n' + private)
    result = propose(
        value, "TASK-1", states(value), lambda *args: Proposal(pieces=proposed).model_dump_json()
    )
    assert isinstance(result, Proposal)
    secret_absent = private not in result.model_dump_json()
    assert secret_absent
