import json

import pytest

from aegisflow.context.outputs import OutputFacts, OutputRejected, check_draft, complete_output, draft_schema


def test_repro_round_trip():
    draft = {
        "test_id": "case",
        "file": "test.py",
        "command": "test",
        "exit_code": 1,
        "failure_signature": "failed",
        "output_tail": "",
        "failed_before_fix": True,
    }
    checked = check_draft("repro", json.dumps(draft))
    result = complete_output(
        "repro", checked, OutputFacts(changed_files=("test.py",), file_sha256={"test.py": "a" * 64})
    )
    assert json.loads(result)["test_sha256"] == "a" * 64
    assert result == complete_output(
        "repro", checked, OutputFacts(changed_files=("test.py",), file_sha256={"test.py": "a" * 64})
    )
    schema = draft_schema("repro")
    assert schema is not None
    assert "test_sha256" not in schema["properties"]


def test_worker_field_and_secret_key_are_safe():
    secret = "private" + "_marker"
    with pytest.raises(OutputRejected) as rejected:
        check_draft(
            "handoff",
            json.dumps(
                {"task_key": "x", secret: "x", "decisions": [], "open_questions": [], "tests_added": []}
            ),
        )
    assert [(p.path, p.code) for p in rejected.value.problems] == [
        ("", "unknown_field"),
        ("task_key", "worker_field"),
    ]
    assert secret not in repr(rejected.value) and secret not in str(rejected.value)


@pytest.mark.parametrize(
    ("kind", "draft", "facts"),
    [
        (
            "acceptance",
            {
                "criteria": [
                    {
                        "id": "AC-1",
                        "text": "text",
                        "how_to_check": "manual",
                        "required": True,
                        "expected": "yes",
                        "scope": "request",
                        "manual": {
                            "authorized_actor": "owner",
                            "observation": "look",
                            "receipt_scope": "snapshot",
                        },
                    }
                ]
            },
            OutputFacts(producers={"manual": "worker"}),
        ),
        (
            "plan",
            {
                "tasks": [
                    {
                        "key": "TASK-1",
                        "title": "title",
                        "goal": "goal",
                        "allowed_files": ["a.py"],
                        "depends_on": [],
                        "tests": [],
                        "criteria": [],
                        "touches_ui": False,
                        "touches_backend": True,
                        "risk": "low",
                    }
                ],
                "required_suites": [],
            },
            OutputFacts(
                base_sha="0" * 40,
                workflow="flow",
                config_digest="0" * 64,
                plan_version=1,
                acceptance=__import__("aegisflow.contracts.artifacts", fromlist=["Acceptance"]).Acceptance(
                    criteria=()
                ),
                task_skills={"TASK-1": ()},
                missing_skills=(),
            ),
        ),
        (
            "repro",
            {
                "test_id": "case",
                "file": "a.py",
                "command": "test",
                "exit_code": 1,
                "failure_signature": "fail",
                "output_tail": "",
                "failed_before_fix": True,
            },
            OutputFacts(changed_files=("a.py",), file_sha256={"a.py": "a" * 64}),
        ),
        ("tokens", {"used": {}, "proposed": []}, OutputFacts()),
        (
            "prototype",
            {
                "mode": "static_html",
                "preview_urls": [],
                "states": [],
                "components": {"reused": [], "created": []},
                "preview_only_files": ["a.py"],
                "changes": [{"path": "a.py", "task_key": "TASK-1"}],
            },
            OutputFacts(patch=b"patch", snapshot_id="snapshot", changed_files=("a.py",)),
        ),
        (
            "handoff",
            {"decisions": [], "open_questions": [], "tests_added": []},
            OutputFacts(task_key="TASK-1", changed_files=()),
        ),
        ("review", {"verdict": "approve", "must_fix": [], "follow_up": []}, OutputFacts()),
        ("lessons", {"lessons": [], "proposals": []}, OutputFacts()),
    ],
)
def test_structured_round_trip(kind, draft, facts):
    from aegisflow.contracts.artifacts import parse_artifact

    checked = check_draft(kind, json.dumps(draft))
    raw = complete_output(kind, checked, facts)
    assert parse_artifact(kind, raw).model_dump(mode="json") == json.loads(raw)
    assert raw == complete_output(kind, checked, facts)


@pytest.mark.parametrize(
    ("kind", "content", "expected"),
    [
        ("review", '{"verdict":"bad","must_fix":[],"follow_up":[]}', ("verdict", "enum")),
        (
            "review",
            '{"verdict":"approve","must_fix":[{"file":7}],"follow_up":[]}',
            ("must_fix[0].file", "invalid_type"),
        ),
        ("lessons", '{"lessons":[],"lessons":[],"proposals":[]}', ("", "duplicate_json_key")),
        ("lessons", "[" * 100000, ("", "invalid_artifact")),
        ("requirements", "  ", ("", "text_blank")),
    ],
)
def test_bad_drafts(kind, content, expected):
    with pytest.raises(OutputRejected) as rejected:
        check_draft(kind, content)
    assert expected in [(p.path, p.code) for p in rejected.value.problems]


def test_error_limit():
    draft = {"lessons": [{"text": 3, "scope": "no", "evidence": []}] * 10000, "proposals": []}
    with pytest.raises(OutputRejected) as rejected:
        check_draft("lessons", json.dumps(draft))
    assert len(rejected.value.problems) == 20


@pytest.mark.parametrize(
    ("kind", "content", "path"),
    [
        (
            "acceptance",
            {"criteria": [{"check_revision": 4, "evidence_source": "x", "producer": "x"}]},
            "criteria[0].check_revision",
        ),
        ("acceptance", {"criteria": [{"evidence_source": "x"}]}, "criteria[0].evidence_source"),
        ("acceptance", {"criteria": [{"producer": "x"}]}, "criteria[0].producer"),
        *[
            ("plan", {name: "x"}, name)
            for name in (
                "version",
                "digest",
                "base_sha",
                "workflow",
                "acceptance_digest",
                "config_digest",
                "baseline_digest",
                "missing_skills",
            )
        ],
        ("plan", {"tasks": [{"skills": []}]}, "tasks[0].skills"),
        ("repro", {"test_sha256": "x"}, "test_sha256"),
        ("tokens", {"digest": "x"}, "digest"),
        ("prototype", {"patch_sha256": "x"}, "patch_sha256"),
        ("prototype", {"snapshot_id": "x"}, "snapshot_id"),
        ("handoff", {"task_key": "x"}, "task_key"),
        ("handoff", {"changed_files": []}, "changed_files"),
    ],
)
def test_every_worker_field_rejected(kind, content, path):
    with pytest.raises(OutputRejected) as rejected:
        check_draft(kind, json.dumps(content))
    assert (path, "worker_field") in [(p.path, p.code) for p in rejected.value.problems]


def test_cycle_is_rejected():
    task = {
        "key": "TASK-1",
        "title": "t",
        "goal": "g",
        "allowed_files": ["x"],
        "depends_on": ["TASK-1"],
        "tests": [],
        "criteria": [],
        "touches_ui": False,
        "touches_backend": False,
        "risk": "low",
    }
    with pytest.raises(OutputRejected) as rejected:
        check_draft("plan", json.dumps({"tasks": [task], "required_suites": []}))
    assert [(p.path, p.code) for p in rejected.value.problems] == [("", "dependency_cycle")]


def _task(**changes):
    task = {
        "key": "TASK-1",
        "title": "t",
        "goal": "g",
        "allowed_files": ["x"],
        "depends_on": [],
        "tests": [],
        "criteria": [],
        "touches_ui": False,
        "touches_backend": False,
        "risk": "low",
    }
    return task | changes


@pytest.mark.parametrize(
    ("tasks", "expected"),
    [
        ([_task(), _task()], ("", "duplicate_id")),
        ([_task(depends_on=["TASK-9"])], ("", "unknown_dependency")),
        ([_task(touches_ui=True)], ("tasks[0]", "ui_mismatch")),
    ],
)
def test_cross_field_rules_have_their_own_code(tasks, expected):
    with pytest.raises(OutputRejected) as rejected:
        check_draft("plan", json.dumps({"tasks": tasks, "required_suites": []}))
    assert [(p.path, p.code) for p in rejected.value.problems] == [expected]


def test_unsupported_check_goes_back_to_the_model():
    manual = {"authorized_actor": "owner", "observation": "look", "receipt_scope": "snapshot"}
    criterion = {
        "id": "AC-1",
        "text": "t",
        "how_to_check": "manual",
        "required": True,
        "expected": "e",
        "scope": "request",
        "manual": manual,
    }
    draft = check_draft("acceptance", json.dumps({"criteria": [criterion]}))
    with pytest.raises(OutputRejected) as rejected:
        complete_output("acceptance", draft, OutputFacts(producers={"test": "verify"}))
    assert [(p.path, p.code) for p in rejected.value.problems] == [
        ("criteria[0].how_to_check", "check_not_supported")
    ]


def test_repro_requires_changed_existing_file():
    draft = check_draft(
        "repro",
        json.dumps(
            {
                "test_id": "case",
                "file": "a.py",
                "command": "test",
                "exit_code": 1,
                "failure_signature": "fail",
                "output_tail": "",
                "failed_before_fix": True,
            }
        ),
    )
    with pytest.raises(OutputRejected) as rejected:
        complete_output("repro", draft, OutputFacts(changed_files=("a.py",)))
    assert ("file", "file_not_changed") in [(p.path, p.code) for p in rejected.value.problems]


def test_prototype_requires_changed_files():
    draft = check_draft(
        "prototype",
        json.dumps(
            {
                "mode": "static_html",
                "preview_urls": [],
                "states": [],
                "components": {"reused": [], "created": []},
                "preview_only_files": ["b.py"],
                "changes": [{"path": "a.py", "task_key": "TASK-1"}],
            }
        ),
    )
    with pytest.raises(OutputRejected) as rejected:
        complete_output("prototype", draft, OutputFacts(patch=b"", snapshot_id="snapshot", changed_files=()))
    assert [(p.path, p.code) for p in rejected.value.problems] == [
        ("changes[0].path", "file_not_changed"),
        ("preview_only_files[0]", "file_not_changed"),
    ]


def test_unknown_key_never_escapes_exception_context():
    secret = "sensitive" + "_marker"
    try:
        check_draft("lessons", json.dumps({"lessons": [{secret: "x"}], "proposals": []}))
    except OutputRejected as error:
        assert secret not in str(error) and secret not in repr(error)
        assert error.__context__ is None
        assert ("lessons[0]", "unknown_field") in [(p.path, p.code) for p in error.problems]
    else:
        pytest.fail("expected rejection")


def test_schema_removes_worker_fields_and_unused_defs():
    from aegisflow.context.outputs import WORKER_FIELDS

    for kind, paths in WORKER_FIELDS.items():
        schema = draft_schema(kind)
        encoded = json.dumps(schema, sort_keys=True)
        for path in paths:
            assert f'"{path.split(".")[-1]}"' not in encoded
    assert draft_schema("requirements") is None
    plan_schema = draft_schema("plan")
    assert plan_schema is not None
    assert "Skill" not in plan_schema.get("$defs", {})


def test_plan_criterion_coverage():
    from aegisflow.contracts.artifacts import Acceptance, Criterion, ManualCheck
    from aegisflow.contracts.entities import Scope

    acceptance = Acceptance(
        criteria=(
            Criterion(
                id="AC-1",
                text="t",
                how_to_check="manual",
                required=True,
                expected="e",
                producer="worker",
                scope=Scope.REQUEST,
                check_revision=1,
                evidence_source="worker",
                manual=ManualCheck(authorized_actor="owner", observation="o", receipt_scope="snapshot"),
            ),
        )
    )
    draft = check_draft(
        "plan",
        json.dumps(
            {
                "tasks": [
                    {
                        "key": "TASK-1",
                        "title": "t",
                        "goal": "g",
                        "allowed_files": ["a"],
                        "depends_on": [],
                        "tests": [],
                        "criteria": ["AC-2"],
                        "touches_ui": False,
                        "touches_backend": False,
                        "risk": "low",
                    }
                ],
                "required_suites": [],
            }
        ),
    )
    facts = OutputFacts(
        base_sha="0" * 40,
        workflow="flow",
        config_digest="0" * 64,
        plan_version=1,
        acceptance=acceptance,
        task_skills={"TASK-1": ()},
        missing_skills=(),
    )
    with pytest.raises(OutputRejected) as rejected:
        complete_output("plan", draft, facts)
    assert [(p.path, p.code) for p in rejected.value.problems] == [
        ("tasks", "criterion_coverage"),
        ("tasks[0].criteria[0]", "unknown_criterion"),
    ]


def test_invalid_dynamic_key_is_not_in_problem():
    secret = "sensitive" + "_marker "
    with pytest.raises(OutputRejected) as rejected:
        check_draft("tokens", json.dumps({"used": {secret: None}, "proposed": []}))
    assert secret not in repr(rejected.value)
    assert secret not in str(rejected.value)
    assert rejected.value.__context__ is None


def test_schema_closes_objects_including_maps():
    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
            for child in node.values():
                check(child)
        elif isinstance(node, list):
            for child in node:
                check(child)

    check(draft_schema("tokens"))


def test_deterministic_plan_is_not_marked_as_checked_agent_plan():
    from tests.bootstrap.test_scaffold import outputs

    _, plan, _ = outputs("P1", {})
    assert plan.package_policy is None


def test_package_proof_is_bound_to_artifact_scope(tmp_path):
    from pathlib import Path

    from aegisflow.api.artifacts import ArtifactScope, prepare
    from aegisflow.api.blobs import BlobStore
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.execution.packages import check_digest
    from tests.contracts.test_artifacts import plan

    output = tmp_path / "output"
    output.mkdir()
    (output / "diff").write_bytes(b"change")
    scope = ArtifactScope(
        output_dir=output,
        project_id="project",
        request_id="request",
        stage_run_id="run",
        attempt_id="attempt",
        task_id=None,
        kind="diff",
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
    )
    item = prepare(BlobStore(tmp_path / "data"), scope, Path("diff"), "worker")
    value = Plan.model_validate(plan())
    other = item.model_copy(update={"ref": item.ref.model_copy(update={"project_id": "other"})})
    assert check_digest(value, item) != check_digest(value, other)


def test_intake_facts_requires_all_fields_and_strict_flags():
    import json

    from aegisflow.context.outputs import OutputRejected, check_draft, draft_schema

    schema = draft_schema("intake_facts")
    assert schema is not None
    assert set(schema["required"]) == {"changes_data", "changes_api", "large", "reason"}
    good = {"changes_data": False, "changes_api": True, "large": False, "reason": "API change"}
    assert check_draft("intake_facts", json.dumps(good)) == good
    for bad in ({k: v for k, v in good.items() if k != "large"}, good | {"changes_api": "yes"}):
        with pytest.raises(OutputRejected):
            check_draft("intake_facts", json.dumps(bad))
