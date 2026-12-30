"""Bài học từ đầu đến cuối: engine, API thật, database thật, CLI giả, truy hồi bật.

Bước sau dùng đúng kết quả của bước trước; không chèn hàng tri thức bằng tay.
"""

import json
import re

import pytest
from sqlalchemy import func, select

from aegisflow.db import tables as t
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from tests.api.test_knowledge import url
from tests.knowledge.e2e_lab import LESSON, Knowledge
from tests.knowledge.test_prompt import used
from tests.orchestration.conftest import REGISTRY

pytest_plugins = ("tests.delivery.small_lab",)


@pytest.fixture
def kn(small_lab, app, bind_repository, make_project):
    return Knowledge(small_lab, app, bind_repository, make_project)


def rules_part(text):
    """Các khối rule của prompt, nguyên văn."""
    found = re.findall(r"^<<<DATA name=rule/.*?^<<<END sha256=\w+>>>$", text, re.M | re.S)
    assert found
    return found


def knowledge_events(engine, project):
    with engine.connect() as conn:
        return conn.scalars(
            select(t.event.c.type).where(t.event.c.project_id == project, t.event.c.type.like("knowledge.%"))
        ).all()


def test_lesson_of_a_verified_merge_reaches_the_next_request(kn):
    before = kn.ask()
    assert kn.passages(before) == [[]]
    served = kn.taught()["served"]
    after = kn.ask()
    assert kn.passages(after) == [[LESSON]]
    ((data, text),) = kn.runs(after, "plan")
    version = kn.api.version(kn.project, served["versionId"])
    (passage,) = json.loads(re.findall(r"^<<<DATA name=knowledge .*\n(.*)$", text, re.M)[0])["passages"]
    assert (passage["id"], passage["version"], passage["digest"]) == (
        version["sourceId"],
        served["number"],
        served["digest"],
    )
    (saved,) = kn.manifest(kn.project, data.attempt_id).knowledge
    assert (saved.source_id, saved.version, saved.digest, saved.skipped) == (
        version["sourceId"],
        served["number"],
        served["digest"],
        None,
    )
    assert used(kn.engine, data.attempt_id) == {served["versionId"]}
    ((_, plain),) = kn.runs(before, "plan")
    assert rules_part(text) == rules_part(plain)


def test_another_project_sees_nothing_until_the_copy_is_shared(kn):
    served = kn.taught()["served"]
    version = kn.api.version(kn.project, served["versionId"])
    other = kn.other_project()
    traces = (LESSON, version["sourceId"], served["versionId"], served["digest"])

    def unseen():
        request = kn.ask(other)
        ((data, text),) = kn.runs(request, "plan")
        assert kn.manifest(other, data.attempt_id).knowledge == ()
        assert used(kn.engine, data.attempt_id) == set()
        assert not any(trace in text for trace in traces)
        assert kn.api.client.get(f"{url(other)}/sources").json()["items"] == []
        assert knowledge_events(kn.engine, other) == []

    unseen()
    assert kn.shared_sources() == []

    def answer(version_id):
        response = kn.api.client.get(f"{url(other)}/versions/{version_id}")
        return response.status_code, {k: v for k, v in response.json().items() if k != "trace_id"}

    assert answer(served["versionId"]) == answer("0" * 32)
    assert answer(served["versionId"])[0] == 404

    # Bản chép chưa duyệt, chưa xuất bản vẫn chưa tới project khác.
    response = kn.api.step(kn.project, "share", served["versionId"])
    assert response.status_code == 200
    copy = response.json()["value"]["copyVersionId"]
    unseen()
    assert kn.api.step(None, "submit", copy).status_code == 200
    assert kn.api.step(None, "approve", copy).status_code == 200
    unseen()
    published = kn.api.step(None, "publish", copy, extra={"acceptUnmeasured": True})
    assert published.status_code == 200
    request = kn.ask(other)
    assert kn.passages(request) == [[LESSON]]
    ((data, _),) = kn.runs(request, "plan")
    assert used(kn.engine, data.attempt_id) == {copy}
    # Project gốc thấy cả bản của mình lẫn bản chép: cùng nội dung thì chỉ đưa một, là bản của mình.
    own = kn.ask()
    assert kn.passages(own) == [[LESSON]]
    ((data, _),) = kn.runs(own, "plan")
    assert used(kn.engine, data.attempt_id) == {served["versionId"]}


def revoke_during_plan(kn, version_id, reason):
    """Thu hồi qua HTTP khi CLI của lượt plan đang chạy."""
    default = kn.lab.script["plan"]

    def plan(data, work):
        kn.lab.script["plan"] = default
        kn.revoke(version_id, reason)
        return default(data, work)

    kn.lab.script["plan"] = plan
    return kn.ask()


def test_revoked_for_rights_refuses_the_running_result(kn):
    served = kn.taught()["served"]
    copy = kn.share(served["versionId"])
    request = revoke_during_plan(kn, served["versionId"], "rights")
    ((first, _),) = kn.runs(request, "plan")
    assert kn.passages(request) == [[LESSON]]
    assert kn.attempt(first.attempt_id).checkpoint_id is None
    with kn.engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.event.c.payload["reason"].astext).where(
                    t.event.c.type == "attempt.output_rejected",
                    t.event.c.payload["attemptId"].astext == first.attempt_id,
                )
            )
            == "lease_lost"
        )
    kn.recover(first.attempt_id)
    _, (second, text) = kn.runs(request, "plan")
    assert kn.passages(request) == [[LESSON], []]
    assert LESSON not in text
    assert kn.attempt(second.attempt_id).checkpoint_id is not None
    assert kn.api.version(None, copy["versionId"])["status"] == "revoked"
    (shared,) = kn.shared_sources()
    assert shared["revokedReason"] == "rights" and shared["served"] is None
    other = kn.ask(kn.other_project())
    assert kn.passages(other) == [[]]


def test_revoked_as_outdated_lets_the_run_finish(kn):
    served = kn.taught()["served"]
    request = revoke_during_plan(kn, served["versionId"], "outdated")
    ((data, _),) = kn.runs(request, "plan")
    assert kn.passages(request) == [[LESSON]]
    assert kn.attempt(data.attempt_id).checkpoint_id is not None
    assert kn.passages(kn.ask()) == [[]]


def test_lesson_against_a_repository_rule_waits(kn):
    text = "Skip the default limit tests of list notes\n```aegisflow\ntests.required: false\n```"
    kn.learn(kn.merge_bugfix(text))
    item = kn.only_source(kn.project)
    assert item["newest"]["status"] == "pending" and item["served"] is None
    assert re.fullmatch(r"rule_conflict: tests\.required AGENTS\.md:\d+", item["newest"]["holdReason"])
    request = kn.ask()
    assert kn.passages(request) == [[]]
    assert all("Skip the default limit" not in prompt for _, prompt in kn.runs(request, "plan"))


def test_learn_delivered_twice_makes_one_lesson_and_touches_nothing_outside(kn):
    lab = kn.lab
    request = kn.merge_bugfix()

    def outside():
        with kn.engine.connect() as conn:
            operations = conn.scalar(
                select(func.count())
                .select_from(t.external_operation)
                .where(t.external_operation.c.request_id == request.id)
            )
        return (
            operations,
            lab.github.creates,
            lab.github.merges[:],
            len(lab.pushes),
            lab.git(lab.remote, "show-ref"),
            lab.git(lab.clone, "show-ref"),
        )

    before = outside()
    run = kn.learn(request)
    # Job của cùng stage được phát lại: worker không nhận lần hai.
    again = run_stage(
        kn.engine, lab.store, lab.adapter, REGISTRY, EnginePolicy(), kn.project, run.id, "test-worker"
    )
    assert again not in ("accepted", "failed", "rejected")
    assert outside() == before
    kn.only_source(kn.project)
    with kn.engine.connect() as conn:
        counts = [
            conn.scalar(select(func.count()).select_from(table).where(table.c.request_id == request.id))
            for table in (t.knowledge_origin, t.knowledge_learn_run)
        ]
    assert counts == [1, 1]
    assert knowledge_events(kn.engine, kn.project) == ["knowledge.lessons_proposed"]


def test_switch_off_keeps_a_published_lesson_out_of_the_prompt(kn):
    kn.taught()
    kn.switch("off")
    request = kn.ask()
    assert kn.passages(request) == [[]]
    ((data, text),) = kn.runs(request, "plan")
    assert LESSON not in text
    assert kn.manifest(kn.project, data.attempt_id).knowledge == ()
    assert used(kn.engine, data.attempt_id) == set()
    kn.switch("on")
    assert kn.passages(kn.ask()) == [[LESSON]]
