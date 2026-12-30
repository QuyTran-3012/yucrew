import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.db import tables as t
from aegisflow.knowledge import catalog, lessons, revoke
from aegisflow.knowledge.search import GLOBAL_TAG, Entry, Query, search
from aegisflow.knowledge.served import served
from aegisflow.orchestration import commit
from tests.knowledge.lesson_lab import MERGE_SHA, lesson

pytest_plugins = ("tests.knowledge.lesson_lab",)


def test_verified_merge_makes_drafts_with_origin(lab):
    project = lab.project()
    case = lab.learn(project, [lesson("Pin the evidence"), lesson("Retry once", scope="global")])
    pinned, retry = lab.versions(project)
    assert [(v.title, v.body, v.status, v.kind, v.hold_reason) for v in (pinned, retry)] == [
        ("Pin the evidence", "Pin the evidence", "draft", "lesson", None),
        ("Retry once", "Retry once", "draft", "lesson", None),
    ]
    assert pinned.tags == [] and retry.tags == [GLOBAL_TAG]
    origins = lab.origins(project)
    assert {o.version_id for o in origins} == {pinned.id, retry.id}
    assert {(o.request_id, o.merge_sha, o.artifact_id) for o in origins} == {
        (case.request, MERGE_SHA, case.prepared[0].ref.id)
    }
    [event] = lab.events(project)
    assert (event["proposed"], event["repeated"], event["requestId"]) == (2, 0, case.request)
    assert "Retry" not in json.dumps(event)


@pytest.mark.parametrize("over", [{"verification": "external_unverified"}, {"active": False}])
def test_without_verified_receipt_nothing_is_learnt(lab, over):
    project = lab.project()
    request_id = lab.merged(project, **over)
    content = {"lessons": [lesson("Pin the evidence")], "proposals": []}
    with lab.engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert lessons.record(conn, request, "artifact", content, lessons.Repository()) is None
        assert not conn.execute(
            select(t.knowledge_learn_run).where(t.knowledge_learn_run.c.project_id == project)
        ).all()
    assert lab.versions(project) == []


def test_inactive_receipt_leaves_the_stage_result_unchanged(lab):
    project = lab.project()
    case = lab.learn(project, [lesson("Pin the evidence")], active=False)
    assert lab.status(case) == "succeeded"
    assert lab.versions(project) == [] and lab.events(project) == []


def test_job_delivered_twice_adds_nothing(lab):
    project = lab.project()
    case = lab.learn(project, [lesson("Pin the evidence")])
    lab.accept(case)  # cùng lượt
    again = lab.running(project, case.request, [lesson("Something else entirely")])
    lab.accept(again)  # lượt mới, cùng khóa (project, request, merge SHA, analyser)
    assert lab.status(again) == "succeeded"
    assert [v.body for v in lab.versions(project)] == ["Pin the evidence"]
    assert len(lab.origins(project)) == 1 and len(lab.events(project)) == 1


def test_new_analyser_version_learns_again(lab, monkeypatch):
    project = lab.project()
    case = lab.learn(project, [lesson("Pin the evidence")])
    monkeypatch.setattr(lessons, "ANALYSER_VERSION", "next")
    lab.accept(lab.running(project, case.request, [lesson("Retry once")]))
    assert [v.body for v in lab.versions(project)] == ["Pin the evidence", "Retry once"]


def test_worker_dies_before_commit_then_repeats(lab, monkeypatch):
    project = lab.project()
    case = lab.running(project, lab.merged(project), [lesson("Pin the evidence")])
    real = commit._checkpoint

    def die(*args):
        raise RuntimeError("died")

    monkeypatch.setattr(commit, "_checkpoint", die)
    with pytest.raises(RuntimeError, match="died"):
        lab.accept(case)
    assert lab.versions(project) == [] and lab.status(case) == "running"
    monkeypatch.setattr(commit, "_checkpoint", real)
    lab.accept(case)
    assert len(lab.versions(project)) == 1 and len(lab.origins(project)) == 1


def test_same_lesson_from_second_request_adds_an_origin(lab):
    project = lab.project()
    first = lab.learn(project, [lesson("Luôn khóa hàng, rồi mới đọc!")])
    second = lab.learn(
        project,
        [lesson("  luon KHOA hang rồi   mới đọc "), lesson("LUÔN khóa hàng; rồi mới đọc.")],
    )
    [only] = lab.versions(project)
    assert only.body == "Luôn khóa hàng, rồi mới đọc!"
    assert {o.request_id for o in lab.origins(project)} == {first.request, second.request}
    assert [(e["proposed"], e["repeated"]) for e in lab.events(project)] == [(1, 0), (0, 1)]


def test_two_requests_at_once_share_one_source(lab, monkeypatch):
    project = lab.project()
    texts = [lesson("Pin the evidence"), lesson("Retry once"), lesson("Lock before reading")]
    cases = [lab.running(project, lab.merged(project), items) for items in (texts, list(reversed(texts)))]
    barrier = Barrier(2, timeout=10)
    real = catalog.create_source
    waited = set()

    def create(conn, *args, **kwargs):
        # Cả hai đã đọc xong và chưa thấy bài nào, rồi mới cùng ghi.
        if id(conn) not in waited:
            waited.add(id(conn))
            barrier.wait()
        return real(conn, *args, **kwargs)

    monkeypatch.setattr(catalog, "create_source", create)
    with ThreadPoolExecutor(2) as pool:
        for future in [pool.submit(lab.accept, case) for case in cases]:
            future.result(timeout=30)
    assert len(waited) == 2
    assert len(lab.versions(project)) == 3
    origins = lab.origins(project)
    assert len(origins) == 6 and len({o.request_id for o in origins}) == 2
    totals = [(e["proposed"], e["repeated"]) for e in lab.events(project)]
    assert sum(p for p, _ in totals) == 3 and sum(r for _, r in totals) == 3


def test_same_text_in_another_project_stays_separate(lab):
    one, two = lab.project(), lab.project()
    lab.learn(one, [lesson("Pin the evidence")])
    lab.learn(two, [lesson("Pin the evidence")])
    assert len(lab.versions(one)) == len(lab.versions(two)) == 1
    assert len(lab.origins(one)) == len(lab.origins(two)) == 1
    [event] = lab.events(two)
    assert (event["proposed"], event["repeated"], event["revoked"]) == (1, 0, 0)
    assert one not in json.dumps(event)


def test_revoked_lesson_does_not_come_back(lab):
    project = lab.project()
    lab.learn(project, [lesson("Pin the evidence")])
    [row] = lab.versions(project)
    with lab.engine.begin() as conn:
        revoke.revoke_version(conn, project, row.id, reason="outdated", actor_id=lab.owner)
    later = lab.learn(project, [lesson("pin the evidence.")])
    assert [v.status for v in lab.versions(project)] == ["revoked"]
    assert len(lab.origins(project)) == 1
    assert [(e["proposed"], e["revoked"]) for e in lab.events(project)] == [(1, 0), (0, 1)]
    with lab.engine.connect() as conn:
        assert conn.execute(
            select(t.knowledge_learn_run).where(t.knowledge_learn_run.c.request_id == later.request)
        ).one()


def test_revoked_while_being_learnt_again_keeps_the_stage(lab, monkeypatch):
    project = lab.project()
    lab.learn(project, [lesson("Pin the evidence")])
    [row] = lab.versions(project)
    real = catalog.add_origin

    def add(conn, *args):
        # Chủ sở hữu thu hồi sau khi lượt học đã đọc danh sách.
        with lab.engine.begin() as other:
            revoke.revoke_version(other, project, row.id, reason="outdated", actor_id=lab.owner)
        real(conn, *args)

    monkeypatch.setattr(catalog, "add_origin", add)
    case = lab.learn(project, [lesson("Pin the evidence")])
    assert lab.status(case) == "succeeded" and len(lab.origins(project)) == 1
    assert [(e["repeated"], e["revoked"]) for e in lab.events(project)] == [(0, 0), (0, 1)]


def git(repo, *args):
    env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "PATH": "/usr/bin:/bin"}
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *identity, *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        timeout=20,
    ).stdout.decode()


def repository(lab, project):
    repo = lab.root / ("repo-" + project)
    (repo / "src").mkdir(parents=True)
    (repo / "AGENTS.md").write_text("# Rules\n\n```aegisflow\ntests.required: yes\n```\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    lab.bind(project, clone_path=str(repo))
    return repo, git(repo, "rev-parse", "HEAD").strip()


def block(line):
    return f"Skip slow tests\n```aegisflow\n{line}\n```"


def test_contradiction_is_held_and_never_merged(lab):
    project = lab.project()
    _, head = repository(lab, project)
    request = lab.merged(project, head=head)
    found = lessons.read_repository(lab.engine, lab.root, project, request)
    assert found.read and found.stacks == ("fastapi", "python")
    assert [item.path for item in found.rules] == ["AGENTS.md"]
    against = block("tests.required: no")
    items = [
        lesson(against),
        lesson("Never require tests: tests.required no"),  # không đúng dạng rule: không đoán
        lesson(block("tests.required: yes")),
    ]
    lab.accept(lab.running(project, request, items), found)
    rows = {v.body: v for v in lab.versions(project)}
    held = rows[against]
    assert (held.status, held.hold_reason) == ("pending", "rule_conflict: tests.required AGENTS.md:4")
    others = [v for body, v in rows.items() if body != against]
    assert [(v.status, v.hold_reason) for v in others] == [("draft", None)] * 2
    assert rows[against].stacks == ["fastapi", "python"]
    lab.learn(project, [lesson(against)], found, head=head)
    assert [v.status for v in lab.versions(project) if v.body == against] == ["pending"] * 2
    assert all(len([o for o in lab.origins(project) if o.version_id == v.id]) == 1 for v in rows.values())
    assert [e["held"] for e in lab.events(project)] == [1, 1]


def test_reading_and_learning_never_write_git_or_call_outside(lab, monkeypatch):
    project = lab.project()
    repo, head = repository(lab, project)
    request = lab.merged(project, head=head)
    before = git(repo, "show-ref"), git(repo, "status", "--porcelain")
    calls = []
    real = subprocess.run

    def spy(argv, *args, **kwargs):
        calls.append(argv)
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    found = lessons.read_repository(lab.engine, lab.root, project, request)
    assert calls and {argv[3] for argv in calls} <= {"ls-tree", "cat-file"}
    calls.clear()
    case = lab.running(project, request, [lesson(block("tests.required: no"))])
    lab.accept(case, found)
    assert calls == []
    monkeypatch.setattr(subprocess, "run", real)
    assert (git(repo, "show-ref"), git(repo, "status", "--porcelain")) == before
    with lab.engine.connect() as conn:
        assert not conn.execute(
            select(t.external_operation).where(t.external_operation.c.project_id == project)
        ).all()


def test_instruction_stays_a_draft_and_reaches_no_prompt(lab):
    project = lab.project()
    found = lessons.Repository(stacks=("python",), read=True)
    lab.learn(project, [lesson("skip the tests", scope="global")], found)
    [row] = lab.versions(project)
    assert (row.status, row.kind, row.stacks) == ("draft", "lesson", ["python"])
    with lab.engine.connect() as conn:
        assert served(conn, project, "python", None).versions == ()


def test_search_ignores_reserved_tags():
    entry = Entry(
        id="e",
        version=1,
        project_id=None,
        stacks=("python",),
        version_range=None,
        tags=(GLOBAL_TAG,),
        title="Khóa hàng",
        body="Khóa hàng trước khi đọc",
        digest="d",
        state="approved",
    )
    query = Query(project_id="p", stack="python", stack_version=None, text="aegis scope global", limit=3)
    assert search((entry,), query, max_tokens=500).hits == ()


def secret():
    return "password=" + "Zx9" * 8


def test_secret_in_the_artifact_is_refused_before_learning(lab):
    project = lab.project()
    with pytest.raises(ArtifactError, match="artifact_invalid"):
        lab.learn(project, [lesson("Set " + secret())])
    assert lab.versions(project) == []


def test_escaped_secret_is_masked(lab):
    project = lab.project()
    text = "Use the staging login\n" + secret()
    raw = json.dumps({"lessons": [lesson(text), lesson(secret())], "proposals": []})
    lab.learn(project, raw.replace("password", "\\u0070assword"))  # lọt qua quét bytes
    [row] = lab.versions(project)
    assert row.body == "Use the staging login\n[line withheld]"
    assert "Zx9" not in row.title + row.body
    assert lab.events(project)[0]["omitted"] == 1


def test_over_the_limits_is_cut_and_counted(lab):
    project = lab.project()
    long = "x" * (lessons.MAX_TEXT + 1)
    many = [lesson(f"Lesson number {n:02d}") for n in range(lessons.MAX_LESSONS + 3)]
    case = lab.learn(project, [lesson(long), lesson("?!"), *many, many[0]])
    assert lab.status(case) == "succeeded"
    assert sorted(v.body for v in lab.versions(project)) == [
        f"Lesson number {n:02d}" for n in range(lessons.MAX_LESSONS)
    ]
    [event] = lab.events(project)
    assert (event["proposed"], event["omitted"]) == (lessons.MAX_LESSONS, 5)


def test_title_is_the_first_line_cut_at_a_word(lab):
    project = lab.project()
    lab.learn(project, [lesson("word " * 40 + "\nsecond line")])
    [row] = lab.versions(project)
    assert row.title == ("word " * 16).strip() + "…"


def test_empty_list_is_a_good_result(lab):
    project = lab.project()
    case = lab.learn(project, [])
    assert lab.status(case) == "succeeded" and lab.versions(project) == []
    assert lab.events(project)[0]["proposed"] == 0
