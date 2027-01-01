import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import load_context_config
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import ArtifactError, Verify, VerifyCommand
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.transport import Transport
from aegisflow.execution.adapter import LastError, StageResult
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.repro_stage import confirm_repro
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.quality.junit import CaseResult
from aegisflow.quality.runner import SuiteReceipt
from aegisflow.runtime.checkout import checkout
from aegisflow.runtime.diff import compute_diff
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.settings import Settings
from tests.api.test_fake_planning import create_and_drain
from tests.delivery.test_draft_pr import GitHub
from tests.delivery.test_repositories import git
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_routed_adapter import CERTIFIED, HANDOFF, PLAN, StubAdapter

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def small_lab(engine, db, client, signed_in, member_project, bind_repository, tmp_path):
    return SmallLab(engine, client, signed_in, member_project, bind_repository, tmp_path)


class SmallLab:
    def __init__(self, engine, client, signed_in, member_project, bind_repository, tmp_path):
        self.engine, self.client, self.signed_in, self.root = engine, client, signed_in, tmp_path
        spec = importlib.util.spec_from_file_location("req071_builder", ROOT / "scripts/build-req071.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.repo = tmp_path / "source"
        self.base = module.build(self.repo)["commit"]
        self.remote, self.clone = tmp_path / "remote.git", tmp_path / "clone.git"
        git(tmp_path, "clone", "--bare", str(self.repo), str(self.remote))
        git(tmp_path, "clone", "--bare", str(self.remote), str(self.clone))
        self.git = git
        self.project = member_project("small-" + uuid4().hex)
        binding = dict(
            clone_path=str(self.clone),
            remote_sha=self.base,
            identity="https://github.com/example/repo",
            github_repo_id=42,
        )
        self.repository = bind_repository(self.project, **binding)
        save_token(tmp_path, credential_ref(self.project, self.repository), "gh" + "s_" + "x" * 30)
        self.store = BlobStore(tmp_path)
        scanner = tmp_path / "scanner"
        scanner.touch()
        options: dict[str, Any] = dict(
            execution="claude", claude_account="fake", github="real", gitleaks_path=scanner
        )
        self.settings = Settings(
            database_url="postgresql://unused", data_dir=tmp_path, semgrep_venv=tmp_path, **options
        )
        self.policy: EnginePolicy | None = None  # None: chính sách mặc định, không chọn tài khoản.
        self.transport = Transport(None, allow_file=True, url_for=lambda _: str(self.remote))
        self.pushes = []
        push = self.transport.push

        def record_push(*args, **kwargs):
            self.pushes.append(1)
            return push(*args, **kwargs)

        self.transport.push = record_push
        self.github = GitHub(
            SimpleNamespace(github_repo_id=42, branch="", base_branch="main", base_sha=self.base),
            lambda: git(self.remote, "rev-parse", "refs/heads/" + self.github.intent.branch),
        )
        self.script, self.copies, self.checks, self.prompts = {}, {}, [], []
        self.task_diffs, self.second_saw_first, self.writable_workspaces = {}, False, 0
        self.decision, self.security_failure, self.fail_first_task_verify = "approve", False, False
        self.attempt_tasks = {}
        factories = dict(transport_for=lambda _: self.transport, github_for=lambda _: self.github)
        checks = dict(verify=self.verify, security=self.security)
        system = cast(Any, SystemStages)(
            engine,
            self.store,
            self.settings,
            root=ROOT,
            docker=SimpleNamespace(install_id="fake"),
            **factories,
            **checks,
        )
        config = load_context_config(ROOT, REGISTRY, {}).model_copy(update={"skills": ()})
        io: dict[str, Any] = dict(
            store=self.store,
            fake=FakeAdapter(REGISTRY),
            build=self.build,
            workspace=self.workspace,
            diff=self.diff,
        )
        self.adapter = RoutedAdapter(
            engine,
            self.settings,
            REGISTRY,
            config,
            **io,
            certified=CERTIFIED,
            system_stages=system,
            repro=lambda **kw: confirm_repro(**kw, checks=self.repro_checks),
        )

    def repro_checks(self, docker, source, **kwargs):
        target = self.root / ("repro-check-" + uuid4().hex)
        target.mkdir()
        checkout(source, target)
        failed = "? 25 :" in (target / "src/list-notes.mjs").read_text()
        verify = Verify(
            scope=Scope.TASK,
            snapshot_id=kwargs["snapshot_id"],
            head_sha=source.sha,
            commands=(
                VerifyCommand(
                    cmd="node-test", exit_code=1 if failed else 0, duration_s=0.0, output_tail="checked"
                ),
            ),
            suites=(),
            passed=not failed,
        )
        case = CaseResult(
            id="test::wrong-limit",
            status="failed" if failed else "passed",
            duration=None,
            message=None,
            assertion=failed,
        )
        return SuiteReceipt(
            verify=verify,
            blocked=None,
            failures=(("node-test", "tests_failed"),) if failed else (),
            cases=(("node-test", (case,)),),
        )

    def workspace(self, grant, tree, base, *, work=None):
        self.writable_workspaces += int(grant.writable)
        checkout(tree, base)
        target = base.parent / "worker"
        if work is None:
            shutil.copytree(base, target)
        else:
            target.mkdir()
            checkout(work, target)
        self.copies[grant.attempt_id] = target
        return Snapshot(volume=grant.attempt_id, tree_digest="a" * 64)

    def diff(self, snapshot, base, allowed_files):
        result = compute_diff(base, self.copies[snapshot.volume], allowed_files=allowed_files)
        self.task_diffs[self.attempt_tasks.get(snapshot.volume)] = result.changed_files
        return result

    def build(self, **options):
        def run(data, output, stop):
            self.prompts.append((data, options["prompt"](data)))
            identity: dict[str, Any] = dict(
                attempt_id=data.attempt_id, request_id=data.request_id, generation=data.generation
            )
            grant = Grant(
                install_id="fake", policy_epoch=data.policy_epoch, writable=options["allow_write"], **identity
            )
            snapshot = options["workspace"](data, grant)
            work = self.copies[data.attempt_id]
            self.attempt_tasks[data.attempt_id] = data.task_key
            if data.task_key == "TASK-002":
                self.second_saw_first = "? 50 :" in (work / "src/list-notes.mjs").read_text()
            names = adapter_outputs(REGISTRY.stages[data.stage_id], data.workflow, data.design_choice)
            drafts = {}
            for name in names:
                if name in self.script:
                    drafts[name] = self.script[name](data, work)
                elif name == "acceptance":
                    criterion = dict(
                        id="AC-NEW",
                        text="Default limit",
                        how_to_check="test",
                        required=True,
                        expected="50",
                        scope="request",
                        test=dict(suite="node-test", test_id="default-limit"),
                    )
                    drafts[name] = dict(criteria=[criterion])
                elif name == "requirements":
                    drafts[name] = "Update default limit."
                elif name == "intake_facts":
                    drafts[name] = {
                        "changes_data": False,
                        "changes_api": False,
                        "large": False,
                        "reason": "Test request does not change data or API.",
                    }
                elif name == "plan_md":
                    drafts[name] = "Update default and test."
                elif name == "plan":
                    task = PLAN["tasks"][0]
                    first = dict(task, key="TASK-001", allowed_files=["src/list-notes.mjs"])
                    second = dict(
                        task,
                        key="TASK-002",
                        depends_on=["TASK-001"],
                        allowed_files=["test/list-notes.test.mjs"],
                    )
                    first.update(title="Change default limit", goal="Set the default limit to 50")
                    second.update(title="Update expectation", goal="Expect the default limit of 50")
                    drafts[name] = dict(tasks=[first, second], required_suites=["node-test"])
                elif name == "handoff":
                    path = work / (
                        "src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs"
                    )
                    path.write_text(path.read_text().replace("25", "50"))
                    drafts[name] = HANDOFF
                elif name == "lessons":
                    drafts[name] = {"lessons": [], "proposals": []}
                elif name == "review":
                    drafts[name] = {"verdict": "approve", "must_fix": [], "follow_up": []}
            box = options["outputs"](data)
            for name, draft in drafts.items():
                box.submit(name, draft if isinstance(draft, str) else json.dumps(draft))
            box.close()
            try:
                options["collect"](data, snapshot, output, box)
                usage: dict[str, Any] = dict(
                    provider="simulated", adapter_namespace="fake", input_total=100, output_total=16
                )
                receipt = UsageRecord(adapter_call_key=data.attempt_id, **usage)
                return StageResult(receipts=(receipt,))
            except ArtifactError as error:
                return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, cause=LastError(code=error.code))

        return StubAdapter(run)

    def verify(self, **kw):
        data, source, candidate = kw["stage_input"], kw["source"], kw["candidate"]
        head = source.work_sha if source else candidate.head_sha
        self.checks.append(("task" if source else "request", head))
        tree = self.root / ("verify-" + uuid4().hex)
        tree.mkdir()
        checkout(SourceTree(self.clone, head), tree)
        report = {
            "scope": "task" if source else "request",
            "snapshot_id": data.snapshot_id,
            "head_sha": head,
            "commands": [{"cmd": "stand-in", "exit_code": 0, "duration_s": 0.0, "output_tail": "passed"}],
            "suites": [
                dict(id="node-test", executed=1, passed=1, failed=0, skipped=0, test_ids=["default-limit"])
            ],
            "passed": True,
        }
        if source and data.task_key == "TASK-001" and self.fail_first_task_verify:
            self.fail_first_task_verify = False
            report["passed"] = False
            report["commands"][0]["exit_code"] = 1
            report["suites"][0].update(passed=0, failed=1)
        return CheckOutcome(
            outputs={"verify.json": json.dumps(report).encode()},
            head_sha=None if source else head,
            error_kind=None,
            detail=None,
        )

    def security(self, **kw):
        head = kw["candidate"].head_sha
        self.checks.append(("security", head))
        if self.security_failure:
            return CheckOutcome(
                outputs={"security.json": b'{"findings":[],"llm_notes":"Blocked","passed":false}'},
                head_sha=head,
                error_kind=None,
                detail=None,
            )
        content = b'{"findings":[],"llm_notes":"No findings","passed":true}'
        return CheckOutcome(outputs={"security.json": content}, head_sha=head, error_kind=None, detail=None)

    def assert_oracle(self, head, passes):
        node = shutil.which("node")
        if node is None:
            return
        target = self.root / ("oracle-" + uuid4().hex)
        target.mkdir()
        checkout(SourceTree(self.clone, head), target)
        argv = [node, str(ROOT / "backend/tests/fixtures/req071/oracle.mjs"), str(target)]
        result = subprocess.run(argv, capture_output=True, timeout=10, check=False)
        assert (result.returncode == 0) == passes

    def run(self, until=None, workflow="small-change"):
        return self.resume(self.create(workflow=workflow), until)

    def create(self, workflow="small-change"):
        request = create_and_drain(
            self.client, self.signed_in, self.engine, self.store, self.project, drain=False, workflow=workflow
        )
        assert request is not None
        with self.engine.begin() as conn:
            conn.execute(t.request.update().where(t.request.c.id == request.id).values(base_sha=self.base))
        self.github.intent.branch = "aegisflow/" + request.key
        return request

    def resume(self, request, until=None):
        """Chạy tiếp cùng một yêu cầu đến khi hết việc."""
        for _ in range(10):
            run_jobs(self.engine, self.store, self.adapter, policy=self.policy)
            with self.engine.connect() as conn:
                row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
                matching = (t.gate.c.project_id == t.stage_run.c.project_id) & (
                    t.gate.c.gate_run_id == t.stage_run.c.id
                )
                query = (
                    select(t.gate)
                    .join(t.stage_run, matching)
                    .where(
                        t.gate.c.request_id == request.id,
                        t.gate.c.closed_at.is_(None),
                        t.stage_run.c.status == "waiting_approval",
                    )
                )
                gate = conn.execute(query).first()
            if until and until(row):
                return row
            # Cửa PR là chỗ dừng: chủ sở hữu chưa bật merge.
            if gate is None or gate.kind == "pr":
                return row
            response = self.client.post(
                f"/api/v1/projects/{self.project}/requests/{request.id}/approvals",
                json={
                    "gateRunId": gate.gate_run_id,
                    "gate": gate.kind,
                    "revision": gate.revision,
                    "digest": gate.digest,
                    "decision": self.decision,
                    "comment": "Revise plan" if self.decision != "approve" else None,
                },
                headers=self.signed_in
                | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
            )
            assert response.status_code == 200, (response.status_code, gate.kind, gate.revision, row.status)
            if self.decision != "approve":
                with self.engine.connect() as conn:
                    return conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        raise AssertionError("run_not_finished")
