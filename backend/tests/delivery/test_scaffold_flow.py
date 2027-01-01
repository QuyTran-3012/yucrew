"""Request scaffold từ lúc mở tới PR nháp, trên remote bare chỉ có seed."""

import json
import subprocess
import sys

import pytest
from sqlalchemy import insert, select, update

from aegisflow.bootstrap.contracts import TemplateRegistry
from aegisflow.bootstrap.scaffold import NO_BROWSER
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Acceptance, Plan, SystemDesign, digest_of, validate_plan
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.execution.checks import CheckOutcome
from aegisflow.orchestration.outputs import adapter_outputs
from tests.api.test_bootstrap_link import link
from tests.bootstrap.scaffold_support import SEED, TEMPLATE, agreement, rendered
from tests.orchestration.conftest import REGISTRY, run_jobs


class ScaffoldLab:
    """Đặt project bootstrap vào SmallLab: cùng adapter, cùng GitHub giả, khác nhánh gốc."""

    def __init__(self, lab, bind_repository, profile, options):
        self.lab, self.engine = lab, lab.engine
        self.tree = rendered(profile, **options)
        source = lab.root / "seed"
        source.mkdir()
        lab.git(source, "init", "-b", "main")
        (source / "README.md").write_bytes(SEED)
        self.commit(source)
        lab.base = lab.git(source, "rev-parse", "HEAD")
        lab.remote, lab.clone = lab.root / "scaffold.git", lab.root / "scaffold-clone.git"
        lab.git(lab.root, "clone", "--bare", str(source), str(lab.remote))
        lab.git(lab.root, "clone", "--bare", str(lab.remote), str(lab.clone))
        lab.github.intent.base_sha = lab.base
        lab.github.repo_id = lab.github.intent.github_repo_id = 43
        self.source = source
        lab.project = self.bootstrap(agreement(profile, **options))
        lab.repository = bind_repository(
            lab.project,
            clone_path=str(lab.clone),
            remote_sha=lab.base,
            identity="https://github.com/example/demo",
            github_repo_id=43,
        )
        save_token(lab.root, credential_ref(lab.project, lab.repository), "gh" + "s_" + "x" * 30)
        self.failed_suite, self.verified = False, 0
        lab.adapter.system_stages.verify = self.verify

    def commit(self, source):
        self.lab.git(source, "add", ".")
        self.lab.git(source, "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-m", "change")

    def bootstrap(self, agreed):
        with self.engine.begin() as conn:
            conn.execute(
                insert(t.bootstrap_intent).values(
                    id="intent",
                    template_id=agreed.template_id,
                    template_version=agreed.template_version,
                    profile=agreed.profile,
                    options=dict(agreed.options),
                    preview_digest=agreed.preview_digest,
                    owner_login="example",
                    name="demo",
                    visibility="private",
                    default_branch="main",
                    seed_path=agreed.seed_path,
                    seed_digest=agreed.seed_digest,
                    seed_size=len(SEED),
                    allowed_operations=["create_repository", "create_seed"],
                    actor_id=conn.scalar(select(t.owner_credential.c.actor_id)),
                    command_key="agree",
                    status="done",
                )
            )
            for kind, receipt in (
                ("create_repository", {"repository_id": 43, "full_name": "example/demo"}),
                ("create_seed", {"commit_sha": self.lab.base}),
            ):
                conn.execute(
                    insert(t.bootstrap_operation).values(
                        intent_id="intent", kind=kind, status="confirmed", receipt=receipt
                    )
                )
        return link(self.lab.client, self.lab.signed_in, "intent").json()["value"]["projectId"]

    def verify(self, **kw):
        """Thay sandbox: số ca lấy từ chính các file kiểm có trong cây được giao."""
        self.verified += 1
        source, candidate = kw["source"], kw["candidate"]
        head = source.work_sha if source else candidate.head_sha
        names = [
            test
            for entry in SourceTree(self.lab.clone, head).paths()
            for task in kw["plan"].tasks
            for test in task.tests
            if test.startswith(entry.path + "::")
        ]
        failed = int(self.failed_suite)
        report = {
            "scope": "task" if source else "request",
            "snapshot_id": kw["stage_input"].snapshot_id,
            "head_sha": head,
            "commands": [{"cmd": "vitest", "exit_code": failed, "duration_s": 0.0, "output_tail": "ran"}],
            "suites": [
                {
                    "id": "vitest",
                    "executed": len(names),
                    "passed": len(names) - failed,
                    "failed": failed,
                    "skipped": 0,
                    "test_ids": names,
                }
            ],
            "passed": not failed,
        }
        return CheckOutcome(
            outputs={"verify.json": json.dumps(report).encode()},
            head_sha=None if source else head,
            error_kind=None,
            detail=None,
        )

    def start(self):
        response = self.lab.client.post(
            f"/api/v1/projects/{self.lab.project}/bootstrap/scaffold",
            headers=self.lab.signed_in | {"Idempotency-Key": "scaffold"},
        )
        assert response.status_code == 201, response.text
        self.lab.github.intent.branch = "aegisflow/" + response.json()["value"]["key"]
        return self.request()

    def request(self):
        with self.engine.connect() as conn:
            return conn.execute(select(t.request).where(t.request.c.project_id == self.lab.project)).one()

    def jobs(self):
        run_jobs(self.engine, self.lab.store, self.lab.adapter)
        return self.request()

    def runs(self):
        with self.engine.connect() as conn:
            return conn.execute(
                select(t.stage_run.c.stage_id, t.stage_run.c.status)
                .where(t.stage_run.c.project_id == self.lab.project, t.stage_run.c.status != "skipped")
                .order_by(t.stage_run.c.seq)
            ).all()

    def kinds(self):
        with self.engine.connect() as conn:
            return list(
                conn.scalars(select(t.artifact.c.kind).where(t.artifact.c.project_id == self.lab.project))
            )


@pytest.fixture
def scaffold_lab(small_lab, bind_repository):
    def make(profile="P1", **options):
        return ScaffoldLab(small_lab, bind_repository, profile, options)

    return make


@pytest.mark.parametrize(
    "profile,options", [("P1", {}), ("P3", {"domains": ["billing", "coverage"]})], ids=["P1", "P3"]
)
def test_scaffold_reaches_a_draft_with_the_agreed_tree(scaffold_lab, profile, options):
    ours = scaffold_lab(profile, **options)
    lab = ours.lab
    row = lab.resume(ours.start())
    assert row.status == "pr_open", row.blocked_reason
    assert len(lab.pushes) == lab.github.creates == 1
    head = lab.git(lab.remote, "rev-parse", f"refs/heads/aegisflow/{row.key}")
    assert head == row.head_sha
    assert lab.git(lab.remote, "rev-parse", "refs/heads/main") == lab.base
    pushed = SourceTree(lab.remote, head)
    assert {entry.path: pushed.read(entry.path) for entry in pushed.paths()} == {
        file.path: file.content.encode() for file in ours.tree.files
    }
    # Model đầu tiên được gọi là rà soát, và nó đọc đúng commit được đẩy.
    first, *rest = lab.prompts
    assert rest == [] and first[0].head_sha == head
    assert "review" in adapter_outputs(REGISTRY.stages[first[0].stage_id], "scaffold")
    with ours.engine.connect() as conn:
        browser = [
            run
            for run in conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == row.id))
            if "browser_qa" in adapter_outputs(REGISTRY.stages[run.stage_id], "scaffold")
        ]
        assert [run.status for run in browser] == ["skipped"]
        calls = conn.execute(select(t.usage_record)).all()
        assert len(calls) == 1
    # Mỗi task và ứng viên cuối đều qua kiểm tra và quét.
    tasks = 1 + len(options.get("domains", ()))
    assert ours.verified == tasks + 1
    assert ("security", head) in lab.checks


def test_nothing_starts_before_the_plan_is_approved(scaffold_lab):
    ours = scaffold_lab()
    ours.start()
    row = ours.jobs()
    assert row.status == "waiting_approval"
    planning = list(REGISTRY.workflows["scaffold"].planning)
    assert [run.stage_id for run in ours.runs()] == planning
    ours.jobs()
    assert [run.stage_id for run in ours.runs()] == planning
    assert not {"diff", "handoff"} & set(ours.kinds())
    assert ours.lab.prompts == [] and ours.verified == 0 and not ours.lab.pushes
    with ours.engine.connect() as conn:
        digest = conn.scalar(select(t.artifact.c.blob_sha256).where(t.artifact.c.kind == "plan_md"))
    with ours.lab.store.open(digest) as handle:
        assert NO_BROWSER in handle.read().decode()


def test_rejected_plan_generates_nothing_and_offers_the_same_plan(scaffold_lab):
    ours = scaffold_lab()
    ours.lab.decision = "request_changes"
    ours.lab.resume(ours.start())
    row = ours.jobs()
    assert row.status == "waiting_approval"
    assert not {"diff", "handoff"} & set(ours.kinds())
    assert ours.verified == 0 and not ours.lab.pushes
    with ours.engine.connect() as conn:
        plans = conn.scalars(select(t.plan.c.payload).order_by(t.plan.c.version)).all()
    assert [plan["version"] for plan in plans] == [1, 2]
    assert plans[0]["tasks"] == plans[1]["tasks"]


@pytest.mark.parametrize("moment", ["before_plan", "after_approval"])
def test_changed_template_blocks_and_generates_nothing(scaffold_lab, moment):
    ours = scaffold_lab()
    request = ours.start()
    if moment == "after_approval":
        # Template đổi khi plan đang chờ duyệt; resume bên dưới duyệt plan đó.
        ours.jobs()
    files = dict(TEMPLATE.files) | {"src/app/styles.css": "body {}\n"}
    changed = TEMPLATE.model_copy(update={"files": files})
    ours.lab.adapter.system_stages.templates = TemplateRegistry(
        templates={TEMPLATE.id: {TEMPLATE.version: changed}}
    )
    row = ours.lab.resume(request)
    assert (row.status, row.blocked_reason) == ("blocked", "template_changed")
    assert "diff" not in ours.kinds()
    assert ("plan" in ours.kinds()) == (moment == "after_approval")
    assert not ours.lab.pushes and ours.lab.prompts == []


def test_generated_workflow_failure_does_not_open_manager_case(scaffold_lab):
    ours = scaffold_lab()
    ours.failed_suite = True
    row = ours.lab.resume(ours.start())
    with ours.engine.connect() as conn:
        cases = conn.execute(select(t.manager_case.c.id).where(t.manager_case.c.request_id == row.id)).all()
    assert cases == []
    assert (row.status, row.blocked_reason) == ("blocked", "test_fail")


def test_failed_verify_blocks_after_one_try(scaffold_lab):
    ours = scaffold_lab()
    ours.failed_suite = True
    row = ours.lab.resume(ours.start())
    assert (row.status, row.blocked_reason, row.extra_attempts) == ("blocked", "test_fail", 0)
    assert ours.verified == 1
    generate = REGISTRY.workflows["scaffold"].per_task[0]
    assert [run.stage_id for run in ours.runs()].count(generate) == 1
    assert ours.lab.prompts == [] and not ours.lab.pushes


def test_missing_packages_name_the_reason_on_the_request(scaffold_lab):
    ours = scaffold_lab()
    ours.lab.adapter.system_stages.verify = lambda **kw: CheckOutcome(
        outputs={}, head_sha=None, error_kind=ErrorKind.ENVIRONMENT_MISSING, detail="dependencies_disabled"
    )
    row = ours.lab.resume(ours.start())
    assert (row.status, row.blocked_reason) == ("blocked", "dependencies_disabled")
    shown = ours.lab.client.get(f"/api/v1/projects/{ours.lab.project}/requests/{row.id}")
    assert "dependencies_disabled" in shown.text
    assert not ours.lab.pushes


def test_failed_security_blocks_after_one_try(scaffold_lab):
    ours = scaffold_lab()
    ours.lab.security_failure = True
    row = ours.lab.resume(ours.start())
    assert (row.status, row.blocked_reason, row.extra_attempts) == ("blocked", "security_blocked", 0)
    assert ours.lab.prompts == [] and not ours.lab.pushes


def test_review_changes_block_without_a_second_generation(scaffold_lab):
    ours = scaffold_lab()
    ours.lab.script["review"] = lambda data, work: {
        "verdict": "changes",
        "must_fix": [{"task_key": "TASK-001", "file": "README.md", "problem": "Fix", "fix": "Fix"}],
        "follow_up": [],
    }
    row = ours.lab.resume(ours.start())
    assert (row.status, row.blocked_reason, row.extra_attempts) == ("blocked", "review_changes", 0)
    generate = REGISTRY.workflows["scaffold"].per_task[0]
    assert [run.stage_id for run in ours.runs()].count(generate) == 1
    assert len(ours.lab.prompts) == 1 and not ours.lab.pushes


def test_moved_main_is_refused_at_the_start_and_at_the_plan(scaffold_lab):
    ours = scaffold_lab()
    lab = ours.lab
    (ours.source / "other.txt").write_text("x")
    ours.commit(ours.source)
    moved = lab.git(ours.source, "rev-parse", "HEAD")
    lab.git(lab.clone, "fetch", str(ours.source), "main")

    def point(sha):
        with ours.engine.begin() as conn:
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.project_id == lab.project)
                .values(remote_sha=sha)
            )

    point(moved)
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/bootstrap/scaffold",
        headers=lab.signed_in | {"Idempotency-Key": "moved"},
    )
    assert response.json()["reasons"] == ["base_moved"]
    # Nhánh gốc đổi giữa lúc mở và lúc worker nhận: base của request không còn là seed.
    point(lab.base)
    ours.start()
    point(moved)
    row = ours.jobs()
    assert row.base_sha == moved
    assert (row.status, row.blocked_reason) == ("blocked", "base_moved")
    assert "plan" not in ours.kinds()


def test_worker_without_template_access_never_invents_a_plan(scaffold_lab):
    ours = scaffold_lab()
    ours.lab.adapter.system_stages = None
    ours.start()
    row = ours.jobs()
    assert (row.status, row.blocked_reason) == ("blocked", "environment_missing")
    assert "plan" not in ours.kinds()


@pytest.fixture
def design_lab(scaffold_lab, request):
    profile = getattr(request, "param", "P1")
    ours = scaffold_lab(profile, **({"domains": ["billing"]} if profile == "P3" else {}))
    lab = ours.lab
    cli = lab.root / "planning-cli.py"
    cli.write_text(
        "import json, sys\n"
        "name = sys.argv[1]\n"
        "drafts = json.load(sys.stdin)\n"
        "print(json.dumps(drafts[name]))\n"
    )
    drafts = {
        "requirements": "Create an application from the agreed Next.js template.",
        "acceptance": {
            "criteria": [
                {
                    "id": "AC-1",
                    "text": "The agreed application shell is available.",
                    "how_to_check": "manual",
                    "required": True,
                    "expected": "The shell opens.",
                    "scope": "request",
                    "manual": {
                        "authorized_actor": "owner",
                        "observation": "Open the application shell.",
                        "receipt_scope": "head",
                    },
                }
            ]
        },
        "intake_facts": {
            "changes_data": False,
            "changes_api": False,
            "large": False,
            "reason": "Create an application on an empty repository.",
        },
        "system_design": {
            "stack": [
                {
                    "id": "nextjs",
                    "name": "Next.js",
                    "version": "16.4.6",
                    "library_id": None,
                    "in_library": False,
                    "reason": "Use the version pinned in the agreed template.",
                }
            ],
            "components": [],
            "connections": [],
            "data": [],
            "api": [],
            "layout": [],
            "decisions": [
                {
                    "id": "template-choice",
                    "choice": "Use the agreed Next.js shell.",
                    "alternatives": "A custom application shell.",
                    "reason": "Preserve the agreed preview.",
                }
            ],
            "assumptions": [],
        },
        "system_design_review": {"findings": []},
    }
    calls = []

    def answer(name):
        def run(data, work):
            calls.append((data.stage_id, name))
            result = subprocess.run(
                (sys.executable, str(cli), name),
                input=json.dumps(drafts),
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            return json.loads(result.stdout)

        return run

    lab.script.update({name: answer(name) for name in drafts})
    return ours, drafts, calls


def start_design(ours):
    lab = ours.lab
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/bootstrap/scaffold",
        headers=lab.signed_in | {"Idempotency-Key": "scaffold-design"},
        json={"designChoice": "auto"},
    )
    assert response.status_code == 201, response.text
    lab.github.intent.branch = "aegisflow/" + response.json()["value"]["key"]
    return ours.request()


def test_scaffold_design_from_created_request_to_waiting_plan_gate(design_lab):
    ours, drafts, calls = design_lab
    lab = ours.lab
    start_design(ours)
    row = ours.jobs()
    assert (row.workflow, row.status, row.blocked_reason) == (
        "scaffold-design",
        "waiting_approval",
        None,
    ), ours.runs()
    assert row.design_scope == "full" and row.design_review_state == "reviewed"
    planning = REGISTRY.workflows[row.workflow].planning
    assert ours.runs() == [
        (stage, "waiting_approval" if index == len(planning) - 1 else "succeeded")
        for index, stage in enumerate(planning)
    ]
    assert [data.stage_id for data, _ in lab.prompts] == list(planning[1:4])
    assert sorted(name for _, name in calls) == sorted(drafts)
    with ours.engine.connect() as conn:
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.request_id == row.id)).all()
        plan = Plan.model_validate(conn.scalar(select(t.plan.c.payload).where(t.plan.c.request_id == row.id)))
        gate = conn.execute(select(t.gate).where(t.gate.c.request_id == row.id)).one()
    intake = next(item for item in artifacts if item.kind == "acceptance")
    acceptance = Acceptance.model_validate(intake.content)
    design_ref = next(item for item in artifacts if item.kind == "system_design")
    design = SystemDesign.model_validate(design_ref.content)
    validate_plan(plan, acceptance, design)
    assert plan.acceptance_digest == digest_of(acceptance)
    assert plan.design_digest == digest_of(design)
    assert gate.digest == plan.digest
    assert gate.design_bundle["system_design"] == design_ref.sha256
    review = next(item for item in artifacts if item.kind == "system_design_review")
    assert gate.design_bundle["system_design_review"] == review.sha256
    assert len([item for item in artifacts if item.kind == "acceptance"]) == 1
    requirements = [item for item in artifacts if item.kind == "requirements"]
    assert len(requirements) == 1
    with lab.store.open(requirements[0].blob_sha256) as handle:
        assert handle.read().decode() == drafts["requirements"]
    assert plan.tasks[0].criteria == ("AC-1",)
    assert plan.tasks[-1].design_refs == ("template-choice",)
    assert plan.tasks[-1].allowed_files == ("docs/architecture/design-decisions.md",)
    assert not {"diff", "handoff"} & set(ours.kinds())
    assert not lab.pushes and ours.verified == 0
    assert ours.jobs().status == "waiting_approval"
    assert len(calls) == len(drafts)


def template_acceptance(drafts):
    drafts["acceptance"] = {
        "criteria": [
            {
                "id": "AC-1",
                "text": "The template welcome action renders.",
                "how_to_check": "test",
                "required": True,
                "expected": "The template test passes.",
                "scope": "request",
                "test": {
                    "suite": "vitest",
                    "test_id": (
                        "src/features/welcome/welcome-feature.test.tsx::"
                        "welcome feature > renders the welcome action"
                    ),
                },
            }
        ]
    }


def complete_design(ours, drafts):
    template_acceptance(drafts)
    start_design(ours)
    row = ours.jobs()
    assert row.status == "waiting_approval", row.blocked_reason
    with ours.engine.connect() as conn:
        gate = conn.execute(select(t.gate).where(t.gate.c.request_id == row.id)).one()
    response = ours.lab.client.post(
        f"/api/v1/projects/{ours.lab.project}/requests/{row.id}/approvals",
        headers=ours.lab.signed_in
        | {"Idempotency-Key": "approve-design", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "plan",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
            # Fixture không nhập Library; chủ sở hữu chọn tiếp tục với stack đã nêu.
            "outsideStackChoice": "continue",
        },
    )
    assert response.status_code == 200, response.text
    row = ours.lab.resume(row)
    assert row.status == "pr_open", (row.blocked_reason, ours.runs())
    return row


@pytest.mark.parametrize("design_lab", ["P1", "P3"], indirect=True)
def test_scaffold_design_after_approval_preserves_preview_bytes(design_lab):
    ours, drafts, calls = design_lab
    row = complete_design(ours, drafts)
    lab = ours.lab
    pushed = SourceTree(lab.remote, row.head_sha)
    expected = {file.path: file.content.encode() for file in ours.tree.files}
    assert {path: pushed.read(path) for path in expected} == expected
    assert {entry.path for entry in pushed.paths()} == set(expected) | {
        "docs/architecture/design-decisions.md"
    }
    assert b"Use the agreed Next.js shell." in pushed.read("docs/architecture/design-decisions.md")
    assert [data.stage_id for data, _ in lab.prompts] == [
        *REGISTRY.workflows["scaffold-design"].planning[1:4],
        "review",
    ]
    assert len(calls) == len(drafts)


def test_unsupported_template_design_returns_to_designer(design_lab):
    ours, drafts, calls = design_lab
    original = ours.lab.script["system_design"]
    count = 0

    def design(data, work):
        nonlocal count
        count += 1
        if count == 2:
            assert data.last_error.code == "template_design_unsupported"
            assert data.last_error.items == ("rust",)
        value = original(data, work)
        if count == 1:
            value["stack"] = [
                {
                    "id": "rust",
                    "name": "Rust",
                    "version": "1.90",
                    "library_id": None,
                    "in_library": False,
                    "reason": "Use a Rust application instead of the template.",
                }
            ]
        return value

    ours.lab.script["system_design"] = design
    start_design(ours)
    row = ours.jobs()
    assert row.status == "waiting_approval", row.blocked_reason
    assert count == 2
    assert ours.runs() == [
        ("context_pack", "succeeded"),
        ("intake", "succeeded"),
        ("system_design", "succeeded"),
        ("system_design_review", "succeeded"),
        ("scaffold_plan", "failed"),
        ("system_design", "succeeded"),
        ("system_design_review", "succeeded"),
        ("scaffold_plan", "succeeded"),
        ("gate_plan", "waiting_approval"),
    ]
    with ours.engine.connect() as conn:
        grants = conn.execute(select(t.retry_grant).where(t.retry_grant.c.request_id == row.id)).all()
    assert len(grants) == 1 and grants[0].cause == "design_check"
    assert not {"diff", "handoff"} & set(ours.kinds())


def test_unsupported_template_design_exhausts_its_own_retry_limit(design_lab):
    ours, drafts, calls = design_lab
    drafts["system_design"]["stack"] = [
        {
            "id": "wrong-next-version",
            "name": "Next.js",
            "version": "15.0.0",
            "library_id": None,
            "in_library": False,
            "reason": "Choose a different Next.js version.",
        }
    ]
    start_design(ours)
    row = ours.jobs()
    assert (row.status, row.blocked_reason) == ("failed", "retry_limit")
    assert sum(name == "system_design" for _, name in calls) == 3
    with ours.engine.connect() as conn:
        grants = conn.execute(select(t.retry_grant).where(t.retry_grant.c.request_id == row.id)).all()
    assert len(grants) == 2 and all(grant.cause == "design_check" for grant in grants)
    assert not {"plan", "diff", "handoff"} & set(ours.kinds())


def test_first_feature_reads_the_approved_scaffold_design(design_lab):
    ours, drafts, calls = design_lab
    row = complete_design(ours, drafts)
    lab = ours.lab
    drafts["system_design"]["change_reason"] = "Preserve the existing stack; only add a feature boundary."
    drafts["system_design"]["components"] = [
        {"id": "first-feature", "name": "First feature", "responsibility": "Handle the new feature."}
    ]
    lab.script["plan"] = lambda data, work: {
        "tasks": [
            {
                "key": "TASK-001",
                "title": "Add the first feature",
                "goal": "Implement the feature using the existing shell and record the decision.",
                "allowed_files": [
                    "src/features/welcome/welcome-feature.tsx",
                    "docs/architecture/feature-decisions.md",
                ],
                "depends_on": [],
                "tests": [],
                "criteria": ["AC-1"],
                "touches_ui": False,
                "touches_backend": False,
                "risk": "low",
                "design_refs": ["template-choice"],
            }
        ],
        "required_suites": ["vitest"],
    }
    # Giả lập remote đã gộp PR; các blob và quyết định duyệt vẫn do worker/API tạo.
    lab.git(lab.remote, "update-ref", "refs/heads/main", row.head_sha)
    lab.git(lab.clone, "fetch", str(lab.remote), "main:main")
    with ours.engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == lab.project)
            .values(remote_sha=row.head_sha)
        )
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests",
        headers=lab.signed_in | {"Idempotency-Key": "first-feature"},
        json={
            "title": "Add the first feature",
            "workflow": "feature",
            "designChoice": "always",
            "touchesUi": False,
        },
    )
    assert response.status_code == 201, response.text
    run_jobs(lab.engine, lab.store, lab.adapter)
    with ours.engine.connect() as conn:
        feature = conn.execute(
            select(t.request).where(t.request.c.project_id == lab.project, t.request.c.id != row.id)
        ).one()
    assert feature.status == "waiting_approval", feature.blocked_reason
    feature_calls = [(data, prompt) for data, prompt in lab.prompts if data.request_id != row.id]
    design_input, prompt = next(
        (data, prompt) for data, prompt in feature_calls if data.stage_id == "system_design"
    )
    approved = SystemDesign.model_validate_json(design_input.artifacts["approved_system_design"].content)
    with ours.engine.connect() as conn:
        design_id = conn.scalar(
            select(t.artifact.c.id).where(
                t.artifact.c.request_id == row.id, t.artifact.c.kind == "system_design"
            )
        )
    assert design_input.artifacts["approved_system_design"].id == design_id
    assert approved.decisions[0].choice == "Use the agreed Next.js shell."
    assert "Use the agreed Next.js shell." in str(prompt)
    assert len([stage for stage, name in calls if stage == "system_design" and name == "system_design"]) == 2
