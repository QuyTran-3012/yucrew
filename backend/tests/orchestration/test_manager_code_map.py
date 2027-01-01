"""Manager đọc bản đồ theo commit và project thật."""

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.ask_manager import provider
from aegisflow.contracts.artifacts import digest_of
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.delivery.git import _run, run_git
from aegisflow.execution.adapter import LastError
from aegisflow.execution.fake_plan_content import _acceptance, _plan
from aegisflow.execution.task_source import load_candidate, load_task_source
from aegisflow.manager.cycle import CaseCycle
from aegisflow.orchestration import graph_cycle
from aegisflow.orchestration.code_graph import graph_identity, queue
from aegisflow.orchestration.commit import fail_attempt
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.runtime.code_graph import GraphStore, QueryItem, QueryResult
from tests.api.conftest import artifact_row
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY


def stage_for(kind):
    output = {"verify": "verify", "implement": "diff", "review": "review"}[kind]
    return next(key for key, stage in REGISTRY.stages.items() if any(o.name == output for o in stage.outputs))


@pytest.fixture
def mapped_case(engine, commit_case, bind_repository, tmp_path, kind):
    case = commit_case(stage_for(kind))
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == case.r).values(extra_attempts=4))
        fail_attempt(
            conn,
            case.lease,
            ErrorKind.NO_CHANGE,
            registry=REGISTRY,
            policy=EnginePolicy(),
            cause=LastError(code="calculate_total", items=("shared.py",)),
            now=case.at,
        )
    account = SimpleNamespace(id="fake-account", model="strong-model", kind="api_key", cli="codex")

    def answer(*args, **kwargs):
        value = payload("ask_owner")
        value["evidence"][0]["source"] = "history"
        return provider.Answered(
            text=json.dumps(value),
            truncated=False,
            usage=UsageRecord(
                provider="openai",
                model=account.model,
                adapter_namespace="ask_manager",
                adapter_call_key=kwargs["call_id"],
                input_total=20,
                output_total=10,
            ),
        )

    cycle = CaseCycle(
        engine,
        "worker-one",
        REGISTRY,
        case.store,
        pick=lambda conn, **kwargs: account,
        call=answer,
        clock=lambda: case.at,
    )
    item = SimpleNamespace(case=case, cycle=cycle, answer=answer)
    repo = tmp_path / "clone"
    repo.mkdir()
    run_git(repo, "init", "--quiet")
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    (repo / "initial.txt").write_text("base\n")
    run_git(repo, "add", "initial.txt")
    _run(repo, ("commit", "--quiet", "-m", "base"), None, None, 60, 1024, env)
    origin = repo
    repo = tmp_path / "clone-bare"
    run_git(tmp_path, "clone", "--bare", "--quiet", str(origin), str(repo))
    base = run_git(repo, "rev-parse", "HEAD").decode().strip()
    repository = bind_repository(case.p, clone_path=str(repo), remote_sha=base, code_map=True)
    first = uuid4().hex
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == case.r).values(base_sha=base, head_sha=base))
        conn.execute(update(t.task).where(t.task.c.id == case.task).values(key="TASK-2"))
        conn.execute(
            insert(t.task).values(
                project_id=case.p,
                request_id=case.r,
                id=first,
                key="TASK-1",
                title="First",
                status="completed",
                revision=1,
                token_estimate=1,
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == case.r)).one()
        plan = _plan(
            request, 1, base, _acceptance(), REGISTRY, "TASK-1", {"TASK-1": (), "TASK-2": ("TASK-1",)}
        )
        tasks = tuple(
            task.model_copy(
                update={"allowed_files": ("shared.py",) if task.key == "TASK-1" else ("other.py",)}
            )
            for task in plan.tasks
        )
        plan = plan.model_copy(update={"tasks": tasks})
        plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == case.r)
            .values(payload=plan.model_dump(mode="json"), digest=plan.digest)
        )

    def add(task, kind, content):
        run, attempt = uuid4().hex, uuid4().hex
        digest = case.store.write(content)
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=run,
                    task_id=task,
                    stage_id=REGISTRY.workflows["feature"].per_task[0],
                    scope="task",
                    revision=1,
                    plan_version=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=case.p,
                    request_id=case.r,
                    stage_run_id=run,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                )
            )
            conn.execute(
                insert(t.artifact).values(
                    **artifact_row(
                        case.p,
                        case.r,
                        run,
                        attempt,
                        kind,
                        task_id=task,
                        scope="task",
                        sha256=digest,
                        blob_sha256=digest,
                        size_bytes=len(content),
                    )
                )
            )

    add(
        first,
        "diff",
        b"diff --git a/shared.py b/shared.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/shared.py\n@@ -0,0 +1,4 @@\n"
        b"+def calculate_total():\n+    return 1\n+def caller():\n+    return calculate_total()\n",
    )
    add(first, "handoff", b"handoff")
    add(
        case.task,
        "diff",
        b"diff --git a/other.py b/other.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/other.py\n@@ -0,0 +1 @@\n+value = 1\n",
    )
    data: Any = SimpleNamespace(
        project_id=case.p,
        request_id=case.r,
        task_key="TASK-2",
        manager_note=None,
        fresh_environment=False,
        run_id=case.run,
        plan_version=1,
        base_sha=base,
        title="Request",
        request_key="REQ-001",
    )
    source = load_task_source(engine, case.store, clone=repo, stage_input=data)
    assert source is not None and source.start_sha != source.work_sha
    candidate = load_candidate(engine, case.store, clone=repo, stage_input=data)
    assert candidate.head_sha not in (source.start_sha, source.work_sha)
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(seq=text("DEFAULT")))
        if kind == "verify":
            report = artifact_row(
                case.p,
                case.r,
                case.run,
                case.lease.attempt_id,
                "verify",
                task_id=case.task,
                scope="task",
                content={
                    "commands": [
                        {"cmd": "test", "exit_code": 1, "output_tail": "shared.py calculate_total() failed"}
                    ]
                },
            )
            conn.execute(insert(t.artifact).values(**report))
        elif kind == "review":
            report = artifact_row(
                case.p,
                case.r,
                case.run,
                case.lease.attempt_id,
                "review",
                scope="request",
                content={"must_fix": [{"text": "shared.py calculate_total() failed"}]},
            )
            conn.execute(insert(t.artifact).values(**report))
    item.cycle.code_map_install = "test-install"
    return SimpleNamespace(
        item=item, repo=repo, repository=repository, source=source, candidate=candidate.head_sha, data=data
    )


def ready(engine, root, project, repository, commit, request):
    with engine.begin() as conn:
        queue(conn, project, repository, commit, "manual", request_id=request)
    image = "sha256:" + "a" * 64

    def build(clone, data, identity, sha, **kwargs):
        return GraphStore(data).publish(
            identity, sha, b'{"nodes":[],"links":[]}', image=image, files=1, duration=1
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(graph_cycle, "image_digest", lambda _: image)
        cycle = graph_cycle.GraphCycle(engine, root, "test-install", builder=build, image=image)
        assert cycle.run(lambda: False)
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.code_graph.c.state).where(
                    t.code_graph.c.project_id == project,
                    t.code_graph.c.repository_id == repository,
                    t.code_graph.c.commit_sha == commit,
                )
            )
            == "ready"
        )


@pytest.mark.parametrize("kind", ["verify", "implement", "review"])
def test_manager_uses_real_request_commit(engine, mapped_case, kind):
    f = mapped_case
    item, case = f.item, f.item.case
    commit = {"verify": f.source.work_sha, "implement": f.source.start_sha, "review": f.candidate}[kind]
    ready(engine, case.store.root, case.p, f.repository, commit, case.r)
    asked, messages = [], []

    def query(clone, root, identity, sha, questions, **kwargs):
        asked.append((clone, identity, sha, questions))
        return tuple(
            QueryResult(state="found", items=(QueryItem(path="shared.py", line=3, name="caller"),))
            if typ == "callers"
            else QueryResult(
                state="found", items=(QueryItem(path="shared.py", line=1, name="calculate_total"),)
            )
            for typ, _ in questions
        )

    def answer(*args, **kwargs):
        messages.extend(args[3])
        return item.answer(*args, **kwargs)

    item.cycle.code_map_query = query
    item.cycle.call = answer
    assert item.cycle.run()
    assert asked and all(
        (a[0], a[1], a[2]) == (f.repo, graph_identity(case.p, f.repository), commit) for a in asked
    )
    questions = [question for call in asked for question in call[3]]
    assert ("outline", "shared.py") in questions
    assert ("def", "calculate_total") in questions
    assert ("callers", "calculate_total") in questions
    data = json.loads(next(m.content for m in messages if m.role == "user"))
    assert any("calculate_total" in p["text"] and "shared.py" in p["text"] for p in data["pieces"])
    piece = next(p for p in data["pieces"] if p["id"] == "code_map")
    assert "shared.py:1 calculate_total (definition, guess) task=TASK-1" in piece["text"]
    assert "shared.py:3 caller (callers, guess) task=TASK-1" in piece["text"]


@pytest.mark.parametrize("kind", ["verify"])
@pytest.mark.parametrize("mode", ["off", "other-project"])
def test_manager_does_not_query_disabled_or_other_project_map(
    engine, mapped_case, make_project, bind_repository, mode
):
    f = mapped_case
    item, case = f.item, f.item.case
    commit = f.source.work_sha
    if mode == "off":
        ready(engine, case.store.root, case.p, f.repository, commit, case.r)
        with engine.begin() as conn:
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.id == f.repository)
                .values(code_map=False)
            )
    else:
        other = make_project("other-map")
        repository = bind_repository(other, clone_path=str(f.repo), remote_sha=commit, code_map=True)
        ready(engine, case.store.root, other, repository, commit, None)
    asked, messages = [], []

    def query(*args, **kwargs):
        asked.append(args)
        return ()

    def answer(*args, **kwargs):
        messages.extend(args[3])
        return item.answer(*args, **kwargs)

    item.cycle.code_map_query = query
    item.cycle.call = answer
    assert item.cycle.run()
    assert not asked
    data = json.loads(next(m.content for m in messages if m.role == "user"))
    piece = next(p for p in data["pieces"] if p["id"] == "code_map_note")
    assert ("off" if mode == "off" else "not ready") in piece["text"]
