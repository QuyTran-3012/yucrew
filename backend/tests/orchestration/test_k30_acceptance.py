"""Kiểm tra verify với các revision Git thật và ba nơi gọi."""

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Plan, SystemDesign, Verify, VerifySuite, digest_of
from aegisflow.contracts.entities import Scope
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.checks import run_verify
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.task_source import TaskSource
from aegisflow.orchestration import graph_cycle, worker
from aegisflow.orchestration.code_graph import queue
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from aegisflow.runtime import code_graph
from aegisflow.runtime.code_graph import GraphError, GraphStore
from tests.api.test_gate_scope import profile
from tests.delivery.small_lab import small_lab  # noqa: F401
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_checks import inputs, receipt
from tests.orchestration.test_routed_adapter import CERTIFIED, PLAN
from tests.quality.test_impact import boxed_parser
from tests.quality.test_impact_uses import check, repository  # noqa: F401
from tests.runtime.test_code_graph_docker import git_fixture


def test_three_callers_verify_with_and_without_impact(repository):  # noqa: F811

    repo, commit = repository
    old = commit(
        {
            "lib.py": "def run(a): pass\n",
            **{f"{name}.py": "from lib import run\nrun(1)\n" for name in ("a", "b", "c")},
        }
    )
    cli = repo.parent / "fake-cli.py"
    cli.write_text(
        "from pathlib import Path\nimport sys\nr = Path(sys.argv[1])\n"
        "names = ('a', 'b') if sys.argv[2] == 'implement' else ('c',)\n"
        "if sys.argv[2] == 'implement': (r / 'lib.py').write_text('def run(a,b): pass\\n')\n"
        "for name in names: (r / (name + '.py')).write_text('from lib import run\\nrun(1,2)\\n')\n"
    )
    subprocess.run((sys.executable, str(cli), str(repo), "implement"), check=True, capture_output=True)
    changed = commit({})

    def verify(revision, enabled):
        args = inputs(task=True)
        args.update(
            clone=repo,
            source=TaskSource(start_sha=old, work_sha=revision, seed=None, handoffs={}, seed_dropped=False),
        )
        result = run_verify(
            **args,
            checks=lambda *a, **kw: receipt(),
            impact=(lambda before, after: check(repository, before, after)) if enabled else None,
        )
        return Verify.model_validate_json(result.outputs["verify.json"])

    report = verify(changed, True)
    assert not report.passed and report.impact is not None
    assert [(p.path, p.line) for p in report.impact.places if p.state == "broken"] == [("c.py", 2)]
    assert any("c.py:2" in command.output_tail for command in report.commands)
    without = verify(changed, False)
    assert without.passed and without.impact is None
    subprocess.run((sys.executable, str(cli), str(repo), "repair"), check=True, capture_output=True)
    fixed = commit({})
    assert verify(fixed, True).passed


def test_deleted_function_and_dynamic_call_reaches_suite(repository):  # noqa: F811

    repo, commit = repository
    old = commit({"lib.py": "def run(a): pass\n", "use.py": "from lib import run\nrun(1)\n"})
    deleted = commit({"lib.py": "# removed\n"})
    result = check(repository, old, deleted)
    assert [(p.path, p.line, p.reason) for p in result.places if p.state == "broken"] == [
        ("use.py", 2, "removed")
    ]
    dynamic_base = commit(
        {
            "lib.py": "def run(a): pass\n",
            "use.py": (
                "import importlib\nmodule = importlib.import_module('lib')\n"
                "getattr(module, ''.join(('r', 'un')))(1)\n"
            ),
        }
    )
    changed = commit({"lib.py": "def run(a,b): pass\n"})

    image_name = os.environ["YUCREW_GRAPH_TEST_IMAGE"]

    image = subprocess.check_output(
        ("docker", "image", "inspect", "--format", "{{.Id}}", image_name), text=True
    ).strip()
    data = repo.parent / "data"
    install = "k30-dynamic-" + uuid4().hex
    code_graph.build(repo, data, "repository", dynamic_base, install=install, image=image)
    answer = code_graph.query(repo, data, "repository", dynamic_base, "callers", "run", install=install)
    assert all(item.path != "use.py" for item in answer.items)

    def ask(repo, data, identity, sha, questions, **kwargs):
        kwargs["install"] = install
        return code_graph.query_many(repo, data, identity, sha, questions, **kwargs)

    result = check(repository, dynamic_base, changed, ask=ask)
    assert result.counts.broken == 0
    suite = subprocess.run((sys.executable, "use.py"), cwd=repo, capture_output=True, check=False)
    assert suite.returncode != 0 and b"TypeError" in suite.stderr
    args = inputs(task=True)
    args.update(
        clone=repo,
        source=TaskSource(
            start_sha=dynamic_base, work_sha=changed, seed=None, handoffs={}, seed_dropped=False
        ),
    )
    outcome = run_verify(
        **args,
        checks=lambda *a, **kw: receipt(passed=suite.returncode == 0),
        impact=lambda a, b: check(repository, a, b, ask=ask),
    )
    report = Verify.model_validate_json(outcome.outputs["verify.json"])
    assert not report.passed and report.impact is not None and report.impact.counts.broken == 0


def test_api_field_and_shared_type_are_not_silently_accepted(repository):  # noqa: F811

    _, commit = repository
    old = commit(
        {
            "api.py": (
                "class User:\n name: str\n@router.get('/users', response_model=User)\ndef read(): pass\n"
            ),
            "web/types.ts": "export interface User { name: string }\n",
            "web/page.ts": "import { User } from './types';\nfunction render(u: User) {return u.name}\n",
        }
    )
    new = commit(
        {"api.py": "class User:\n label: str\n@router.get('/users', response_model=User)\ndef read(): pass\n"}
    )
    result = check(repository, old, new, syntax_parser=boxed_parser)
    assert [(p.path, p.line) for p in result.places if p.state == "broken"] == [("web/page.ts", 2)]
    result = check(repository, old, new)
    assert result.state == "not_checked"
    assert "front_end_not_checked" in result.reasons


def test_only_new_import_cycles_are_reported(repository):  # noqa: F811

    repo, commit = repository
    old = commit(
        {
            "a.py": "from b import b\ndef a(): return b()\n",
            "b.py": "from a import a\ndef b(): return a()\n",
            "c.py": "def c(): pass\n",
        }
    )
    new = commit(
        {
            "b.py": "from a import a\nfrom c import c\ndef b(): return a(), c()\n",
            "c.py": "from b import b\ndef c(): return b()\n",
        }
    )

    image_name = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
    image = subprocess.check_output(
        ("docker", "image", "inspect", "--format", "{{.Id}}", image_name), text=True
    ).strip()
    install = "k30-cycles-" + uuid4().hex
    for sha in (old, new):
        code_graph.build(repo, repo.parent / "data", "repository", sha, install=install, image=image)

    def ask(repo, data, identity, sha, questions, **kwargs):
        kwargs["install"] = install
        return code_graph.query_many(repo, data, identity, sha, questions, **kwargs)

    cycles = ask(repo, repo.parent / "data", "repository", new, (("cycles", None),), install=install)
    assert cycles[0].state == "found", cycles
    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("b.py", "c.py"),)


def test_graph_for_new_and_existing_repositories_keeps_status(
    engine, make_project, bind_repository, tmp_path, monkeypatch
):

    image_name = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
    image = subprocess.check_output(
        ("docker", "image", "inspect", "--format", "{{.Id}}", image_name), text=True
    ).strip()

    def builder(repo, data, identity, sha, **kwargs):
        return graph_cycle.build(repo, data, identity, sha, **kwargs)

    rows = []
    for name in ("new", "existing"):
        project = make_project("k30-" + name)
        repo = tmp_path / name
        commit = git_fixture(repo)
        (repo / "untracked.txt").write_text("local work\n")
        before = subprocess.check_output(("git", "status", "--porcelain", "--ignored"), cwd=repo)
        binding = bind_repository(project, clone_path=str(repo), remote_sha=commit, code_map=name == "new")
        with engine.begin() as conn:
            if name == "existing":
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.id == binding)
                    .values(code_map=True)
                )
            queue(conn, project, binding, commit, "connected")
        rows.append((repo, binding, before))
    cycle = graph_cycle.GraphCycle(
        engine, tmp_path / "data", "k30-acceptance-" + uuid4().hex, builder=builder, image=image
    )
    for _ in rows:
        assert cycle.run(lambda: False)
    with engine.connect() as conn:
        states = dict(conn.execute(select(t.code_graph.c.repository_id, t.code_graph.c.state)).all())
    for repo, binding, before in rows:
        assert states[binding] == "ready"
        assert subprocess.check_output(("git", "status", "--porcelain", "--ignored"), cwd=repo) == before


@pytest.mark.parametrize("fault", ("image_unavailable", "build_failed", "worker_stopped"))
def test_graph_fault_does_not_stop_verify(
    fault,
    engine,
    make_project,
    bind_repository,
    tmp_path,
    monkeypatch,
    repository,  # noqa: F811
):

    repo, commit = repository
    old = commit({"lib.py": "def run(a): pass\n"})
    new = commit({"lib.py": "def run(a): return a\n"})
    project = make_project("k30-" + fault)
    binding = bind_repository(project, clone_path=str(repo), remote_sha=new, code_map=True)
    with engine.begin() as conn:
        queue(conn, project, binding, new, "connected")
    image = "sha256:" + "a" * 64
    monkeypatch.setattr(graph_cycle, "reconcile_boxes", lambda _: None)

    def image_digest(_):
        if fault == "image_unavailable":
            raise GraphError("image_unavailable")
        return image

    class WorkerDied(BaseException):
        pass

    def builder(repo_path, data, identity, sha, **kwargs):
        if fault == "worker_stopped":
            raise WorkerDied
        raise GraphError("build_failed")

    monkeypatch.setattr(graph_cycle, "image_digest", image_digest)
    cycle = graph_cycle.GraphCycle(engine, tmp_path / "graphs", "k30-fault", builder=builder)
    if fault == "worker_stopped":
        with pytest.raises(WorkerDied):
            cycle.run(lambda: False)
        with engine.begin() as conn:
            assert conn.scalar(select(t.code_graph.c.state)) == "building"
            conn.execute(
                update(t.code_graph).values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
    else:
        assert cycle.run(lambda: False)
        with engine.connect() as conn:
            assert conn.scalar(select(t.code_graph.c.error_code)) == fault
    args = inputs(task=True)
    args.update(
        clone=repo, source=TaskSource(start_sha=old, work_sha=new, seed=None, handoffs={}, seed_dropped=False)
    )
    outcome = run_verify(
        **args, checks=lambda *a, **kw: receipt(), impact=lambda a, b: check(repository, a, b)
    )
    report = Verify.model_validate_json(outcome.outputs["verify.json"])
    assert report.passed and report.impact is not None
    if fault == "worker_stopped":
        cycle.builder = lambda r, d, i, s, **kw: GraphStore(d).publish(
            i, s, b'{"nodes":[],"links":[]}', image=image, files=1, duration=1
        )
        assert cycle.run(lambda: False)
        with engine.connect() as conn:
            assert conn.scalar(select(t.code_graph.c.state)) == "ready"


def test_worker_continues_request_while_graph_build_is_stopped(
    client, signed_in, member_project, bind_repository, engine, database_url, tmp_path, monkeypatch
):

    project = member_project("graph-worker")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, repo, "a" * 40, "connected")
    entered = threading.Event()
    exited = threading.Event()
    observed = []
    responses = []

    def blocked(*args, stop, **kwargs):
        entered.set()
        while not stop():
            threading.Event().wait(0.05)
        exited.set()
        raise GraphError("build_stopped")

    monkeypatch.setattr(graph_cycle, "image_digest", lambda _image: "sha256:" + "b" * 64)
    service = worker.WorkerService(
        engine,
        BlobStore(tmp_path),
        FakeAdapter(REGISTRY),
        REGISTRY,
        EnginePolicy(),
        database_url,
        data_dir=tmp_path,
    )
    assert service.graph_cycle is not None
    service.graph_cycle.builder = blocked

    def observe():
        if not entered.wait(15):
            service.stopping = True
            return
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={"title": "Graph worker", "workflow": "small-change", "touchesUi": False, "draft": False},
            headers=signed_in | {"Idempotency-Key": "graph-worker"},
        )
        responses.append(response.status_code)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            with engine.connect() as conn:
                if conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project).limit(1)):
                    observed.append(True)
                    break
            threading.Event().wait(0.05)
        service.stopping = True

    watcher = threading.Thread(target=observe)
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    watcher.start()
    try:
        service.run(False)
    finally:
        service.stopping = True
        watcher.join(timeout=30)
        for number, handler in handlers.items():
            signal.signal(number, handler)
    assert entered.is_set()
    assert responses == [201]
    assert observed == [True]
    assert exited.is_set()


@pytest.mark.parametrize("fault", ("image_unavailable", "build_failed"))
def test_worker_continues_request_after_graph_fault(
    fault, client, signed_in, member_project, bind_repository, engine, database_url, tmp_path, monkeypatch
):

    project = member_project("k30-worker-" + fault)
    binding = bind_repository(project, remote_sha="a" * 40)
    with engine.begin() as conn:
        queue(conn, project, binding, "a" * 40, "connected")
    monkeypatch.setattr(graph_cycle, "reconcile_boxes", lambda _: None)

    def image(_):
        if fault == "image_unavailable":
            raise GraphError(fault)
        return "sha256:" + "a" * 64

    def failed(*args, **kwargs):
        raise GraphError("build_failed")

    monkeypatch.setattr(graph_cycle, "image_digest", image)
    service = worker.WorkerService(
        engine,
        BlobStore(tmp_path),
        FakeAdapter(REGISTRY),
        REGISTRY,
        EnginePolicy(),
        database_url,
        data_dir=tmp_path,
    )
    assert service.graph_cycle is not None
    service.graph_cycle.builder = failed
    observed = []

    def watch():
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                with engine.connect() as conn:
                    code = conn.scalar(
                        select(t.code_graph.c.error_code).where(t.code_graph.c.project_id == project)
                    )
                if code == fault:
                    break
                threading.Event().wait(0.05)
            else:
                return
            response = client.post(
                f"/api/v1/projects/{project}/requests",
                json={"title": "Graph fault", "workflow": "small-change", "touchesUi": False, "draft": False},
                headers=signed_in | {"Idempotency-Key": "k30-worker-fault"},
            )
            observed.append(response.status_code)
            while time.monotonic() < deadline:
                with engine.connect() as conn:
                    if conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project).limit(1)):
                        observed.append("attempt")
                        break
                threading.Event().wait(0.05)
        finally:
            service.stopping = True

    watcher = threading.Thread(target=watch)
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    watcher.start()
    try:
        service.run(False)
    finally:
        service.stopping = True
        watcher.join(timeout=35)
        for number, handler in handlers.items():
            signal.signal(number, handler)
    assert observed == [201, "attempt"]


def test_plain_import_cycle_is_found_with_real_graph(repository):  # noqa: F811

    repo, commit = repository
    old = commit({"a.py": "import b\n", "b.py": "import a\n", "c.py": "pass\n"})
    new = commit({"b.py": "import a\nimport c\n", "c.py": "import b\n"})
    image_name = os.environ["YUCREW_GRAPH_TEST_IMAGE"]
    image = subprocess.check_output(
        ("docker", "image", "inspect", "--format", "{{.Id}}", image_name), text=True
    ).strip()
    install = "k30-plain-" + uuid4().hex
    for sha in (old, new):
        code_graph.build(repo, repo.parent / "data", "repository", sha, install=install, image=image)

    def ask(repo, data, identity, sha, questions, **kwargs):
        kwargs["install"] = install
        return code_graph.query_many(repo, data, identity, sha, questions, **kwargs)

    result = check(repository, old, new, ask=ask)
    assert result.new_cycles == (("b.py", "c.py"),)


def test_worker_retries_fake_cli_for_unfixed_caller(small_lab, engine, database_url, monkeypatch):  # noqa: F811

    lab = small_lab
    sources = {
        "src/lib.py": "def run(a): pass\n",
        **{f"src/{name}.py": "from lib import run\nrun(1)\n" for name in ("a", "b", "c")},
    }
    for name, content in sources.items():
        (lab.repo / name).write_text(content)
    env = os.environ | {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@invalid",
        "GIT_AUTHOR_DATE": "1767225600 +0000",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@invalid",
        "GIT_COMMITTER_DATE": "1767225600 +0000",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    for args in (("add", "src"), ("commit", "--quiet", "-m", "fixture")):
        subprocess.run(
            ("git", "-C", str(lab.repo), "-c", "core.hooksPath=/dev/null", *args),
            env=env,
            check=True,
            capture_output=True,
        )
    lab.base = lab.git(lab.repo, "rev-parse", "HEAD")
    for target in (lab.remote, lab.clone):
        lab.git(target, "fetch", str(lab.repo), "+HEAD:refs/heads/main")
    lab.github.intent.base_sha = lab.base
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == lab.repository)
            .values(remote_sha=lab.base)
        )

    first = dict(PLAN["tasks"][0], key="TASK-001", allowed_files=list(sources))
    second = dict(
        PLAN["tasks"][0], key="TASK-002", depends_on=["TASK-001"], allowed_files=["test/list-notes.test.mjs"]
    )
    lab.script["plan"] = lambda data, work: {"tasks": [first, second], "required_suites": ["node-test"]}
    cli = lab.root / "fake-k30-cli.py"
    cli.write_text(
        "from pathlib import Path\nimport sys\nr = Path(sys.argv[1])\n"
        "names = ('a', 'b') if sys.argv[2] == 'implement' else ('c',)\n"
        "if sys.argv[2] == 'implement': (r / 'src/lib.py').write_text('def run(a,b): pass\\n')\n"
        "for n in names: (r / ('src/' + n + '.py')).write_text('from lib import run\\nrun(1,2)\\n')\n"
    )
    calls = []
    repair_attempts = []

    def edit(data, work):
        if data.task_key == "TASK-001":
            mode = "implement" if not calls else "repair"
            calls.append(mode)
            if mode == "repair":
                repair_attempts.append(data.attempt_id)
            subprocess.run((sys.executable, str(cli), str(work), mode), check=True, capture_output=True)
        else:
            path = work / "test/list-notes.test.mjs"
            path.write_text(path.read_text().replace("25", "50"))
        return {"decisions": [], "open_questions": [], "tests_added": []}

    lab.script["handoff"] = edit
    reports = []

    def verify(**kwargs):
        def suite(docker, tree, **options):
            base_receipt = receipt(scope=options["scope"])
            assert base_receipt.verify is not None
            report = base_receipt.verify.model_copy(
                update={
                    "head_sha": tree.sha,
                    "snapshot_id": options["snapshot_id"],
                    "suites": (
                        VerifySuite(
                            id="node-test",
                            executed=1,
                            passed=1,
                            failed=0,
                            skipped=0,
                            test_ids=("default-limit",),
                        ),
                    ),
                }
            )
            return base_receipt.model_copy(update={"verify": report})

        result = run_verify(**kwargs, checks=suite)
        if result.outputs.get("verify.json"):
            reports.append(Verify.model_validate_json(result.outputs["verify.json"]))
        return result

    lab.adapter.system_stages.verify = verify

    service = worker.WorkerService(
        engine,
        lab.store,
        lab.adapter,
        REGISTRY,
        EnginePolicy(),
        database_url,
        data_dir=lab.root,
        settings=lab.settings,
    )
    service.runtime.factory = lambda loaded: lab.adapter

    def run_worker(engine, store, adapter, *, policy=None):
        outcomes = []
        for _ in range(100):
            relay(engine, REGISTRY)
            with engine.connect() as conn:
                job = conn.execute(
                    text("SELECT id, args FROM procrastinate_jobs WHERE status = 'todo' ORDER BY id LIMIT 1")
                ).first()
            if job is None:
                return outcomes
            outcomes.append(
                service.runtime.run(engine, store, job.args["project_id"], job.args["run_id"], "k30-worker")
            )
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = :id"), {"id": job.id}
                )
        raise AssertionError("worker_not_idle")

    monkeypatch.setattr("tests.delivery.small_lab.run_jobs", run_worker)
    row = lab.run()
    with engine.connect() as conn:
        errors = (
            conn.execute(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id))
            .scalars()
            .all()
        )
    assert row.status == "pr_open", (
        [error for error in errors if error],
        [
            (r.scope, [(c.cmd, c.exit_code, c.output_tail) for c in r.commands])
            for r in reports
            if not r.passed
        ],
        row.status,
        row.blocked_reason,
        calls,
        [(r.passed, r.impact.state if r.impact else None) for r in reports],
    )
    assert calls == ["implement", "repair"]
    assert any("src/c.py:2" in prompt for data, prompt in lab.prompts if data.attempt_id in repair_attempts)
    failed = next(report for report in reports if report.scope == Scope.TASK and not report.passed)
    assert failed.impact is not None
    assert [(p.path, p.line) for p in failed.impact.places if p.state == "broken"] == [("src/c.py", 2)]
    assert any("src/c.py:2" in command.output_tail for command in failed.commands)
    assert any(report.scope == Scope.TASK and report.passed for report in reports)
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.retry_grant.c.cause).where(
                    t.retry_grant.c.request_id == row.id, t.retry_grant.c.cause == "fix"
                )
            )
            == "fix"
        )


@pytest.mark.parametrize(("scope", "has_code"), (("delta", True), ("full", False)))
def test_system_design_scopes_reach_plan_gate_through_routed_adapter(small_lab, engine, scope, has_code):  # noqa: F811
    lab = small_lab
    if not has_code:
        lab.git(lab.repo, "rm", "-r", "--", ".")
        (lab.repo / "README.md").write_text("Repository documentation only.\n", encoding="utf-8")
        lab.git(lab.repo, "add", "README.md")
        lab.git(
            lab.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@invalid",
            "commit",
            "--quiet",
            "-m",
            "documentation-only-base",
        )
        lab.base = lab.git(lab.repo, "rev-parse", "HEAD")
        for target in (lab.remote, lab.clone):
            lab.git(target, "fetch", str(lab.repo), "+HEAD:refs/heads/main")
        with engine.begin() as conn:
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.id == lab.repository)
                .values(remote_sha=lab.base)
            )

    lab.script["intake_facts"] = lambda data, work: {
        "changes_data": scope == "delta",
        "changes_api": False,
        "large": False,
        "reason": "A data boundary change." if scope == "delta" else "A new repository needs a full design.",
    }
    lab.script["system_design"] = lambda data, work: {
        "stack": [],
        "components": [
            {"id": "request-boundary", "name": "Request boundary", "responsibility": "Validate requests."}
        ],
        "connections": [],
        "data": [],
        "api": [],
        "layout": [],
        "decisions": [
            {
                "id": "request-path",
                "choice": "Keep the API boundary",
                "alternatives": "Inline the handler",
                "reason": "Preserve a clear request boundary.",
            }
        ],
        "assumptions": [],
        "change_reason": "No existing stack is removed.",
    }
    lab.script["system_design_review"] = lambda data, work: {"findings": []}
    lab.script["plan"] = lambda data, work: {
        "tasks": [
            dict(
                PLAN["tasks"][0],
                key="TASK-001",
                allowed_files=["src/list-notes.mjs", "docs/architecture/decision.md"],
                design_refs=["request-path"],
            )
        ],
        "required_suites": ["node-test"],
    }

    with engine.begin() as conn:
        account_id = uuid4().hex
        claude_account_id = uuid4().hex
        conn.execute(
            insert(t.runtime_account),
            [
                dict(
                    id=account_id,
                    provider="openai",
                    label="Fake reviewer",
                    status="active",
                    kind="chatgpt",
                    position=0,
                ),
                dict(
                    id=claude_account_id,
                    provider="anthropic",
                    label="Fake author",
                    status="active",
                    kind="api_key",
                    position=0,
                ),
            ],
        )
        conn.execute(
            insert(t.runtime_account_model),
            [
                dict(
                    account_id=account,
                    model=model,
                    status="available",
                    allowed=True,
                    source="fake",
                    checked_at=datetime.now(UTC),
                )
                for account in (account_id, claude_account_id)
                for model in ("cheap", "strong")
            ],
        )
        conn.execute(
            insert(t.automatic_model),
            [
                dict(cli=cli, tier=tier, model=tier, revision=1, changed_by="owner")
                for cli in ("claude", "codex")
                for tier in ("cheap", "strong")
            ],
        )
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item="reviewer",
                level="",
                choices=[{"account_id": account_id, "model": "strong"}],
                revision=1,
                changed_by="owner",
            )
        )
    lab.adapter.certified = CERTIFIED | {("codex", "read")}
    lab.adapter.builds["codex"] = lab.adapter.build
    profile(engine, "claude")
    profile(engine, "codex")
    lab.policy = EnginePolicy(
        select_accounts=True,
        account_ids=(("claude", claude_account_id), ("codex", account_id)),
        model_defaults=tuple(
            (cli, tier, tier) for cli in ("claude", "codex") for tier in ("cheap", "strong")
        ),
    )
    request = lab.create(workflow="feature")
    row = lab.resume(request, until=lambda current: current.status == "waiting_approval")

    with engine.connect() as conn:
        stages = conn.execute(
            select(t.stage_run)
            .where(t.stage_run.c.request_id == request.id)
            .order_by(t.stage_run.c.step_index)
        ).all()
        design_artifact = conn.execute(
            select(t.artifact).where(
                t.artifact.c.request_id == request.id, t.artifact.c.kind == "system_design"
            )
        ).one()
        plan_row = conn.execute(select(t.plan).where(t.plan.c.request_id == request.id)).one()

    assert row.status == "waiting_approval"
    expected_stages: list[tuple[str, str, str | None]] = [
        ("context_pack", "succeeded", None),
        ("intake", "succeeded", None),
        ("system_design", "succeeded", None),
    ]
    expected_stages.append(
        (
            "system_design_review",
            "succeeded" if scope == "full" else "skipped",
            None if scope == "full" else "condition false: request.needs_design_review",
        )
    )
    expected_stages.extend(
        [
            ("plan", "succeeded", None),
            ("gate_plan", "waiting_approval", None),
        ]
    )
    assert [(item.stage_id, item.status, item.reason) for item in stages] == expected_stages
    with lab.store.open(design_artifact.blob_sha256) as handle:
        design = SystemDesign.model_validate_json(handle.read())
    plan = Plan.model_validate(plan_row.payload)
    assert design.scope == scope
    assert plan.design_digest == digest_of(design)


def _exercise_design_review_worker(small_lab, engine, *, exhausted, consider=False):  # noqa: F811
    lab = small_lab
    designs = []
    reviews = []
    lab.script["intake_facts"] = lambda data, work: {
        "changes_data": True,
        "changes_api": False,
        "large": True,
        "reason": "A data boundary change.",
    }

    def design(data, work):
        designs.append(data)
        return {
            "stack": [],
            "components": [
                {"id": "request-boundary", "name": "Request boundary", "responsibility": "Validate requests."}
            ],
            "connections": [],
            "data": [],
            "api": [],
            "layout": [],
            "decisions": [
                {
                    "id": "request-path",
                    "choice": f"Keep the API boundary {len(designs)}",
                    "alternatives": "Inline the handler",
                    "reason": "Preserve a clear request boundary.",
                }
            ],
            "assumptions": [],
            "change_reason": "No existing stack is removed.",
        }

    def review(data, work):
        reviews.append(data)
        if exhausted:
            return {
                "findings": [
                    {
                        "id": "bad-ref",
                        "level": "must_fix",
                        "section": "missing",
                        "reason": "Invalid reference.",
                        "suggestion": "Correct it.",
                    }
                ]
            }
        if consider:
            return {
                "findings": [
                    {
                        "id": "optional-index",
                        "level": "consider",
                        "section": "request-path",
                        "reason": "The index may help.",
                        "suggestion": "Consider an index.",
                    }
                ]
            }
        if len(reviews) == 1:
            return {
                "findings": [
                    {
                        "id": "missing-index",
                        "level": "must_fix",
                        "section": "request-path",
                        "reason": "The lookup can scan all rows.",
                        "suggestion": "Add an index for the lookup key.",
                    }
                ]
            }
        return {
            "findings": [
                {
                    "id": "follow-up",
                    "level": "must_fix",
                    "section": "request-path",
                    "reason": "An owner decision remains.",
                    "suggestion": "Record the open issue for the owner.",
                }
            ]
        }

    lab.script["system_design"] = design
    lab.script["system_design_review"] = review
    lab.script["plan"] = lambda data, work: {
        "tasks": [
            dict(
                PLAN["tasks"][0],
                key="TASK-001",
                allowed_files=["src/list-notes.mjs", "docs/architecture/decision.md"],
                design_refs=["request-path"],
            )
        ],
        "required_suites": ["node-test"],
    }

    with engine.begin() as conn:
        account_id = uuid4().hex
        claude_account_id = uuid4().hex
        conn.execute(
            insert(t.runtime_account),
            [
                dict(
                    id=account_id,
                    provider="openai",
                    label="Fake reviewer",
                    status="active",
                    kind="chatgpt",
                    position=0,
                ),
                dict(
                    id=claude_account_id,
                    provider="anthropic",
                    label="Fake author",
                    status="active",
                    kind="api_key",
                    position=0,
                ),
            ],
        )
        conn.execute(
            insert(t.runtime_account_model),
            [
                dict(
                    account_id=account,
                    model=model,
                    status="available",
                    allowed=True,
                    source="fake",
                    checked_at=datetime.now(UTC),
                )
                for account in (account_id, claude_account_id)
                for model in ("cheap", "strong")
            ],
        )
        conn.execute(
            insert(t.automatic_model),
            [
                dict(cli=cli, tier=tier, model=tier, revision=1, changed_by="owner")
                for cli in ("claude", "codex")
                for tier in ("cheap", "strong")
            ],
        )
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item="reviewer",
                level="",
                choices=[
                    {"account_id": claude_account_id, "model": "strong"},
                    {"account_id": account_id, "model": "strong"},
                ],
                revision=1,
                changed_by="owner",
            )
        )
    lab.adapter.certified = CERTIFIED | {("codex", "read")}
    lab.adapter.builds["codex"] = lab.adapter.build
    profile(engine, "claude")
    profile(engine, "codex")
    lab.policy = EnginePolicy(
        select_accounts=True,
        backoff_s=1,
        account_ids=(("claude", claude_account_id), ("codex", account_id)),
        model_defaults=tuple(
            (cli, tier, tier) for cli in ("claude", "codex") for tier in ("cheap", "strong")
        ),
    )
    request = lab.create(workflow="feature")
    if exhausted:

        def make_retry_due():
            with engine.begin() as conn:
                conn.execute(
                    update(t.stage_run)
                    .where(t.stage_run.c.request_id == request.id, t.stage_run.c.not_before.is_not(None))
                    .values(not_before=datetime.now(UTC) - timedelta(seconds=1))
                )

        run_jobs(engine, lab.store, lab.adapter, policy=lab.policy, on_job_done=make_retry_due)
    row = lab.resume(request, until=lambda current: current.status == "waiting_approval")

    with engine.connect() as conn:
        review_attempts = conn.execute(
            select(t.attempt.c.cli, t.attempt.c.error_kind, t.attempt.c.outcome)
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(t.stage_run.c.request_id == request.id, t.stage_run.c.stage_id == "system_design_review")
        ).all()
        review_failures = (
            conn.execute(
                select(t.event.c.payload)
                .where(
                    t.event.c.project_id == request.project_id,
                    t.event.c.type == "stage.failed",
                    t.event.c.payload["requestId"].astext == request.id,
                )
                .order_by(t.event.c.stream_seq)
            )
            .scalars()
            .all()
        )
    assert review_attempts and all(attempt.cli == "codex" for attempt in review_attempts)
    if not exhausted:
        assert not review_failures, [event.get("cause") for event in review_failures]
    assert row.status == "waiting_approval", (
        row.status,
        row.blocked_reason,
        row.current_stage_id,
        len(designs),
        len(reviews),
        review_attempts,
        [event.get("cause", {}).get("code") for event in review_failures],
    )
    with engine.connect() as conn:
        request_row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        runs = conn.execute(
            select(t.stage_run.c.stage_id, t.stage_run.c.status, t.stage_run.c.reason)
            .where(t.stage_run.c.request_id == request.id)
            .order_by(t.stage_run.c.seq)
        ).all()
        review_content = conn.execute(
            select(t.artifact.c.content)
            .where(t.artifact.c.request_id == request.id, t.artifact.c.kind == "system_design_review")
            .order_by(t.artifact.c.revision.desc())
            .limit(1)
        ).scalar_one_or_none()
        assert (
            conn.scalar(
                select(t.retry_grant.c.id)
                .where(t.retry_grant.c.request_id == request.id, t.retry_grant.c.cause == "fix")
                .limit(1)
            )
            is None
        )
        if exhausted:
            assert request_row.extra_attempts == 1
            assert request_row.design_review_state == "unreviewed"
            assert len(designs) == 1
            assert review_failures
            assert (
                conn.scalar(select(t.plan.c.request_id).where(t.plan.c.request_id == request.id)) is not None
            )
            return
        if consider:
            assert len(designs) == len(reviews) == 1
            assert request_row.design_review_state == "reviewed"
            assert request_row.design_review_repaired_digest is None
            assert review_content["findings"][0]["level"] == "consider"
            return
        assert len(designs) == 2, (
            len(reviews),
            request_row.design_review_state,
            request_row.design_review_repaired_digest,
            runs,
            review_content,
        )
        assert len(reviews) == 2
        assert set(designs[1].feedback) >= {"system_design", "system_design_review"}
        assert request_row.design_review_state == "reviewed"
        assert request_row.extra_attempts == 0
        assert [(stage, status) for stage, status, _ in runs].count(("system_design", "succeeded")) == 2
        assert [(stage, status) for stage, status, _ in runs].count(
            ("system_design_review", "succeeded")
        ) == 2
        assert any(
            reason == "superseded"
            for stage, _, reason in runs
            if stage in ("system_design", "system_design_review")
        )


def test_must_fix_repairs_design_once_without_spending_code_attempts(small_lab, engine):  # noqa: F811
    _exercise_design_review_worker(small_lab, engine, exhausted=False)


def test_exhausted_design_review_is_unreviewed_and_plan_gate_opens(small_lab, engine):  # noqa: F811
    _exercise_design_review_worker(small_lab, engine, exhausted=True)


def test_routed_system_design_receives_latest_approved_design(small_lab, engine):  # noqa: F811
    lab = small_lab
    seen_inputs = []
    lab.script["intake_facts"] = lambda data, work: {
        "changes_data": True,
        "changes_api": False,
        "large": False,
        "reason": "A data boundary change.",
    }
    lab.script["system_design"] = lambda data, work: (
        seen_inputs.append(data.artifacts.get("approved_system_design"))
        or {
            "stack": [],
            "components": [
                {
                    "id": "request-boundary",
                    "name": "Request boundary",
                    "responsibility": "Validate requests.",
                }
            ],
            "connections": [],
            "data": [],
            "api": [],
            "layout": [],
            "decisions": [
                {
                    "id": "request-path",
                    "choice": "Keep the API boundary",
                    "alternatives": "Inline the handler",
                    "reason": "Preserve a clear request boundary.",
                }
            ],
            "assumptions": [],
            "change_reason": "No existing stack is removed.",
        }
    )
    lab.script["plan"] = lambda data, work: {
        "tasks": [
            dict(
                PLAN["tasks"][0],
                key="TASK-001",
                allowed_files=["src/list-notes.mjs", "docs/architecture/decision.md"],
                design_refs=["request-path"],
            )
        ],
        "required_suites": ["node-test"],
    }

    first = lab.create(workflow="feature")
    first_row = lab.resume(first, until=lambda current: current.status == "waiting_approval")
    with engine.connect() as conn:
        gate = conn.execute(
            select(t.gate)
            .join(t.stage_run, t.stage_run.c.id == t.gate.c.gate_run_id)
            .where(
                t.gate.c.request_id == first.id,
                t.gate.c.closed_at.is_(None),
                t.stage_run.c.status == "waiting_approval",
            )
        ).one()
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{first.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "plan",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
            "comment": None,
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200, response.text

    second = lab.create(workflow="feature")
    second_row = None
    for _ in range(8):
        second_row = lab.resume(second, until=lambda current: current.status == "waiting_approval")
        if second_row.status == "waiting_approval":
            break

    assert second_row is not None
    assert first_row.status == "waiting_approval"
    assert len(seen_inputs) == 2
    assert seen_inputs[0] is None
    assert seen_inputs[1] is not None
    design = SystemDesign.model_validate_json(seen_inputs[1].content)
    assert design.decisions[0].id == "request-path"


def test_consider_finding_does_not_repair_design(small_lab, engine):  # noqa: F811
    _exercise_design_review_worker(small_lab, engine, exhausted=False, consider=True)
