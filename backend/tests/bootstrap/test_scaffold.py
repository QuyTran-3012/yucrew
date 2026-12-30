import hashlib
import json
from datetime import UTC, datetime

import pytest

from aegisflow.bootstrap.scaffold import (
    NO_BROWSER,
    ScaffoldBlocked,
    build,
    plan_outputs,
    read_base,
    task_outputs,
)
from aegisflow.bootstrap.templates import load_templates, render_old_template
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Acceptance, Handoff, Plan, validate_plan
from aegisflow.delivery.candidate import Checkpoint, assemble
from aegisflow.execution.adapter import StageInput
from tests.bootstrap.scaffold_support import OPTIONS, ROOT, SEED, TEMPLATE, agreement, rendered
from tests.delivery.test_repositories import git

BASE = {"README.md": SEED}
PROFILES = [
    ("P1", {}),
    ("P2", {"integrations": ["mail"]}),
    # `coverage` trùng tên thư mục mà phép so cây thường bỏ qua.
    ("P3", {"domains": ["billing", "coverage"]}),
]


def stage_input(base_sha="a" * 40, version=1):
    return StageInput(
        project_id="p",
        request_id="r",
        request_key="REQ-001",
        title="Scaffold: Demo",
        description=None,
        workflow="scaffold",
        touches_ui=False,
        touches_backend=False,
        stage_id="scaffold_plan",
        task_key=None,
        run_id="run",
        attempt_id="attempt",
        generation=1,
        plan_version=version,
        base_sha=base_sha,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts={},
    )


def outputs(profile, options, base_sha="a" * 40):
    scaffold = build(agreement(profile, **options), TEMPLATE, BASE)
    written = plan_outputs(scaffold, stage_input(base_sha), "c" * 64)
    plan = Plan.model_validate_json(written["plan"])
    return written, plan, {task.key: task_outputs(scaffold, plan, task.key) for task in plan.tasks}


@pytest.fixture
def repo(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-b", "main")
    (source / "README.md").write_bytes(SEED)
    git(source, "add", ".")
    git(source, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-m", "seed")
    return source


@pytest.mark.parametrize("profile,options", PROFILES)
def test_plan_covers_the_tree_and_every_template_test(profile, options):
    written, plan, _ = outputs(profile, options)
    acceptance = Acceptance.model_validate_json(written["acceptance"])
    validate_plan(plan, acceptance)
    tree = rendered(profile, **options)
    paths = [path for task in plan.tasks for path in task.allowed_files]
    assert sorted(paths) == [file.path for file in tree.files]
    assert [task.key for task in plan.tasks] == [f"TASK-{n:03d}" for n in range(1, len(plan.tasks) + 1)]
    assert all(task.depends_on == (() if n == 0 else ("TASK-001",)) for n, task in enumerate(plan.tasks))
    tested = {c.test.test_id.split("::")[0] for c in acceptance.criteria if c.required and c.test}
    assert tested == {file.path for file in tree.files if ".test." in file.path}
    # Mỗi task có ca kiểm của chính nó.
    required = {c.id for c in acceptance.criteria if c.required}
    assert all(required & set(task.criteria) for task in plan.tasks)


def test_test_ids_match_the_names_vitest_reports():
    _, plan, _ = outputs("P3", {"domains": ["billing"]})
    assert [name for task in plan.tasks for name in task.tests] == [
        "src/features/welcome/welcome-feature.test.tsx::welcome feature > renders the welcome action",
        "src/domains/billing/normalize-label.test.ts::billing domain > normalizes a label",
    ]


@pytest.mark.parametrize("profile,options", PROFILES)
def test_patches_build_exactly_the_agreed_tree(repo, profile, options):
    base_sha = git(repo, "rev-parse", "HEAD")
    assert read_base(SourceTree(repo, base_sha)) == BASE
    _, plan, code = outputs(profile, options, base_sha)
    checkpoints = tuple(
        Checkpoint(
            task_key=task.key,
            depends_on=task.depends_on,
            allowed_files=task.allowed_files,
            patch=code[task.key]["diff"],
            patch_sha256=hashlib.sha256(code[task.key]["diff"]).hexdigest(),
        )
        for task in plan.tasks
    )
    candidate = assemble(
        repo, base_sha, checkpoints, tuple(code), message="scaffold", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    result = SourceTree(repo, candidate.head_sha)
    expected = {file.path: file.content.encode() for file in rendered(profile, **options).files}
    assert {entry.path: result.read(entry.path) for entry in result.paths()} == expected
    for task in plan.tasks:
        handoff = Handoff.model_validate_json(code[task.key]["handoff"])
        assert handoff.changed_files == tuple(sorted(task.allowed_files))


def test_seed_readme_is_a_change_not_a_new_file():
    _, _, code = outputs("P1", {})
    patch = code["TASK-001"]["diff"].decode()
    readme = next(part for part in patch.split("diff --git ") if part.startswith("a/README.md"))
    assert "new file mode" not in readme and "-# demo\n" in readme
    assert patch.count("new file mode") == len(rendered().files) - 1


def test_same_input_gives_the_same_bytes():
    assert outputs("P3", {"domains": ["billing"]}) == outputs("P3", {"domains": ["billing"]})


def test_owner_reads_that_no_browser_check_runs():
    written, plan, _ = outputs("P1", {})
    acceptance = Acceptance.model_validate_json(written["acceptance"])
    assert NO_BROWSER in written["plan_md"].decode()
    assert NO_BROWSER in written["requirements"].decode()
    [criterion] = [c for c in acceptance.criteria if NO_BROWSER in c.text]
    assert (criterion.required, criterion.how_to_check) == (False, "manual")
    assert not any(task.touches_ui for task in plan.tasks)


@pytest.mark.parametrize("change", ["content", "withdrawn", "missing", "option"])
def test_template_that_differs_from_the_agreement_generates_nothing(change):
    agreed, template = agreement(), TEMPLATE
    if change == "content":
        files = dict(TEMPLATE.files) | {"src/app/styles.css": "body {}\n"}
        template = TEMPLATE.model_copy(update={"files": files})
    elif change == "withdrawn":
        template = TEMPLATE.model_copy(update={"status": "withdrawn"})
    elif change == "missing":
        template = None
    else:
        agreed = agreed.model_copy(update={"options": dict(agreed.options) | {"project_name": "Other"}})
    with pytest.raises(ScaffoldBlocked) as error:
        build(agreed, template, BASE)
    assert error.value.code == "template_changed"


def test_open_agreement_to_the_withdrawn_version_is_refused():
    old = load_templates(ROOT).templates["next-web"]["1.0.0"]
    options = OPTIONS | {"profile": "P1"}
    agreed = agreement().model_copy(
        update={"template_version": "1.0.0", "preview_digest": render_old_template(old, options).digest}
    )
    with pytest.raises(ScaffoldBlocked) as error:
        build(agreed, old, BASE)
    assert error.value.code == "template_changed"


@pytest.mark.parametrize("base", [{}, {"README.md": b"# other\n"}, BASE | {"extra.txt": b"x"}])
def test_base_that_is_not_the_seed_is_refused(base):
    with pytest.raises(ScaffoldBlocked) as error:
        build(agreement(), TEMPLATE, base)
    assert error.value.code == "base_moved"


def test_repository_with_a_second_file_is_not_the_seed(repo):
    (repo / "extra.txt").write_text("x")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-m", "more")
    with pytest.raises(ScaffoldBlocked) as error:
        read_base(SourceTree(repo, git(repo, "rev-parse", "HEAD")))
    assert error.value.code == "base_moved"


def test_code_is_refused_when_the_approved_scope_differs():
    scaffold = build(agreement(), TEMPLATE, BASE)
    written = plan_outputs(scaffold, stage_input(), "c" * 64)
    data = json.loads(written["plan"])
    data["tasks"][0]["allowed_files"].pop()
    with pytest.raises(ScaffoldBlocked) as error:
        task_outputs(scaffold, Plan.model_validate(data), "TASK-001")
    assert error.value.code == "template_changed"
