"""API tri thức: vòng đời qua HTTP, precondition, idempotency và phạm vi người đọc."""

import hashlib
import json
import logging
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from aegisflow.api import knowledge_commands
from aegisflow.api.knowledge_views import line_hunks
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.knowledge import catalog
from aegisflow.knowledge.served import served
from tests.knowledge.test_catalog import evaluation

SHA = "c" * 40
SHARED = "/api/v1/knowledge"


def url(project):
    return SHARED if project is None else f"/api/v1/projects/{project}/knowledge"


@pytest.fixture
def seed(engine, owner):
    """Một nguồn corpus với bản nháp đầu, ghi thẳng qua catalog."""

    def make(project, body="alpha beta", *, title="Title", stacks=("python",), version_range=None):
        new = catalog.NewSource(
            project_id=project,
            kind="corpus",
            owner_id=owner,
            stacks=stacks,
            version_range=version_range,
        )
        content = catalog.Content(title=title, tags=("tag",), body=body)
        with engine.begin() as conn:
            return catalog.create_source(conn, new, content, catalog.CorpusFile(path="a.md"))

    return make


@pytest.fixture
def manager(app, engine):
    """Người đọc không phải chủ: thành viên đúng của các project được truyền vào."""

    def use(*projects):
        actor_id = uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(insert(t.actor).values(id=actor_id, kind="manager", name="manager"))
            for project in projects:
                conn.execute(insert(t.project_member).values(project_id=project, actor_id=actor_id))
        app.dependency_overrides[require_actor] = lambda: Actor(id=actor_id, kind="manager")

    yield use
    app.dependency_overrides.clear()


class Api:
    def __init__(self, client: TestClient, headers: dict[str, str]):
        self.client, self.headers = client, headers

    def version(self, project, version_id):
        return self.client.get(f"{url(project)}/versions/{version_id}").json()

    def source(self, project, source_id):
        return self.client.get(f"{url(project)}/sources/{source_id}").json()

    def post(self, project, path, body, *, object_id, key=None, revision=None, etag=None):
        revision = body["revision"] if revision is None else revision
        headers = self.headers | {"Idempotency-Key": key or uuid.uuid4().hex}
        if etag != "":
            headers["If-Match"] = etag or etag_of(object_id, revision)
        return self.client.post(f"{url(project)}/{path}", json=body, headers=headers)

    def step(self, project, verb, draft_id, *, key=None, etag=None, extra=None, **seen):
        current = self.version(project, draft_id)
        body = {"revision": current["revision"], "digest": current["digest"]} | seen | (extra or {})
        if verb == "publish":
            body.setdefault("sourceRevision", self.source(project, current["sourceId"])["source"]["revision"])
        path = f"versions/{draft_id}/{verb}"
        return self.post(project, path, body, object_id=draft_id, key=key, etag=etag)

    def on_source(self, project, verb, source_id, *, key=None, etag=None, extra=None, **seen):
        current = self.source(project, source_id)
        body = {
            "revision": current["source"]["revision"],
            "digest": current["source"]["newest"]["digest"],
        }
        return self.post(
            project,
            f"sources/{source_id}/{verb}",
            body | seen | (extra or {}),
            object_id=source_id,
            key=key,
            etag=etag,
        )

    def publish(self, project, draft_id):
        for verb in ("submit", "approve"):
            assert self.step(project, verb, draft_id).status_code == 200
        response = self.step(project, "publish", draft_id, extra={"acceptUnmeasured": True})
        assert response.status_code == 200, response.text


@pytest.fixture
def api(client, signed_in):
    return Api(client, signed_in)


def bodies(engine, project):
    with engine.connect() as conn:
        return [item.entry.body for item in served(conn, project, "python", None).versions]


def error(response):
    return response.status_code, response.json()["code"]


@pytest.mark.parametrize("shared", [False, True])
def test_draft_to_served_over_http(api, engine, seed, member_project, shared):
    project = member_project("p")
    scope = None if shared else project
    first = seed(scope)
    edited = api.on_source(
        scope, "drafts", first.source_id, extra={"title": "New", "tags": ["x"], "body": "edited text"}
    )
    assert edited.status_code == 200, edited.text
    draft_id = edited.json()["value"]["versionId"]
    assert bodies(engine, project) == []
    api.publish(scope, draft_id)
    assert bodies(engine, project) == ["edited text"]
    detail = api.source(scope, first.source_id)
    assert detail["source"]["served"]["versionId"] == draft_id
    assert [v["status"] for v in detail["versions"]] == ["published", "draft"]
    assert [d["action"] for d in detail["decisions"]] == ["approve", "publish"]
    assert [o["path"] for o in detail["origins"]] == ["a.md", "a.md"]
    with engine.connect() as conn:
        logged = conn.scalars(
            select(t.audit_log.c.action)
            .where(t.audit_log.c.action.startswith("knowledge."))
            .order_by(t.audit_log.c.id)
        ).all()
        events = conn.scalars(select(t.event.c.type).where(t.event.c.type.startswith("knowledge."))).all()
    verbs = ["knowledge.draft", "knowledge.submit", "knowledge.approve", "knowledge.publish"]
    assert logged == verbs
    assert sorted(events) == ([] if shared else sorted(verbs))
    revoked = api.step(scope, "revoke", draft_id, extra={"reason": "outdated"})
    assert revoked.status_code == 200, revoked.text
    assert bodies(engine, project) == []


@pytest.mark.parametrize("verb", ["submit", "approve", "publish", "revoke", "share"])
def test_stale_view_is_refused_at_each_step(api, seed, member_project, verb):
    project = member_project("p")
    draft = seed(project)
    order = ["submit", "approve", "publish"]
    for earlier in order[: order.index(verb) if verb in order else 0]:
        assert api.step(project, earlier, draft.version_id).status_code == 200
    extra = {"revoke": {"reason": "outdated"}, "publish": {"acceptUnmeasured": True}}.get(verb)
    before = api.version(project, draft.version_id)
    stale = api.step(project, verb, draft.version_id, extra=extra, revision=before["revision"] + 1)
    assert error(stale) == (412, "stale")
    wrong_tag = api.step(project, verb, draft.version_id, extra=extra, etag='"other"')
    assert error(wrong_tag) == (412, "stale")
    assert error(api.step(project, verb, draft.version_id, extra=extra, etag="")) == (
        428,
        "precondition_required",
    )
    changed = api.step(project, verb, draft.version_id, extra=extra, digest="0" * 64)
    assert error(changed) == (412, "stale_digest")
    assert api.version(project, draft.version_id) == before


def test_stale_source_commands(api, seed, member_project):
    project = member_project("p")
    draft = seed(project)
    text = {"title": "T", "body": "other"}
    source_revision = api.source(project, draft.source_id)["source"]["revision"]
    for verb, extra in (("drafts", text), ("revoke", {"reason": "rights"})):
        old = api.on_source(project, verb, draft.source_id, extra=extra, revision=source_revision + 1)
        assert error(old) == (412, "stale")
        assert error(api.on_source(project, verb, draft.source_id, extra=extra, etag="")) == (
            428,
            "precondition_required",
        )
        changed = api.on_source(project, verb, draft.source_id, extra=extra, digest="0" * 64)
        assert error(changed) == (412, "stale_digest")
    assert api.on_source(project, "drafts", draft.source_id, extra=text).status_code == 200
    # Cùng màn hình cũ, gửi lần hai: nguồn đã đổi.
    again = api.on_source(project, "drafts", draft.source_id, extra=text, revision=source_revision)
    assert error(again) == (412, "stale")


def test_publish_checks_the_source_revision(api, seed, member_project):
    project = member_project("p")
    draft = seed(project)
    for verb in ("submit", "approve"):
        api.step(project, verb, draft.version_id)
    response = api.step(
        project, "publish", draft.version_id, extra={"acceptUnmeasured": True, "sourceRevision": 9}
    )
    assert error(response) == (412, "stale_revision")


@pytest.mark.parametrize("shared", [False, True])
def test_repeated_key_gives_the_same_answer(api, engine, seed, member_project, shared):
    scope = None if shared else member_project("p")
    draft = seed(scope)
    seen = {"revision": 1, "digest": draft.digest}
    path = f"versions/{draft.version_id}/submit"
    first = api.post(scope, path, seen, object_id=draft.version_id, key="k1")
    again = api.post(scope, path, seen, object_id=draft.version_id, key="k1")
    assert (first.status_code, first.json()) == (again.status_code, again.json()) == (200, first.json())
    other = api.post(scope, path, seen | {"revision": 2}, object_id=draft.version_id, key="k1")
    assert error(other) == (409, "idempotency_conflict")
    elsewhere = api.post(
        scope, f"versions/{draft.version_id}/approve", seen, object_id=draft.version_id, key="k1"
    )
    assert error(elsewhere) == (409, "idempotency_conflict")
    with engine.connect() as conn:
        submitted = select(t.audit_log.c.id).where(t.audit_log.c.action == "knowledge.submit")
        assert len(conn.scalars(submitted).all()) == 1


def test_publish_without_measurement_needs_acceptance(api, engine, seed, member_project):
    project = member_project("p")
    draft = seed(project)
    for verb in ("submit", "approve"):
        api.step(project, verb, draft.version_id)
    assert api.version(project, draft.version_id)["measurement"]["state"] == "not_measured"
    assert error(api.step(project, "publish", draft.version_id)) == (422, "not_measured")
    assert bodies(engine, project) == []
    accepted = api.step(project, "publish", draft.version_id, extra={"acceptUnmeasured": True})
    assert accepted.status_code == 200
    (publication,) = [
        d for d in api.source(project, draft.source_id)["decisions"] if d["action"] == "publish"
    ]
    assert publication["acceptedUnmeasured"] is True


def _fail(conn, row):
    raise RuntimeError(row.body)


@pytest.mark.parametrize("failure", ["index", "range"])
def test_failing_index_keeps_the_old_version_served(
    api, engine, seed, member_project, monkeypatch, caplog, failure
):
    project = member_project("p")
    first = seed(project, "old secret text")
    api.publish(project, first.version_id)
    if failure == "index":
        monkeypatch.setattr(knowledge_commands, "prove_servable", _fail)
        source_id = first.source_id
        text = {"title": "T", "body": "new secret text"}
        draft_id = api.on_source(project, "drafts", source_id, extra=text).json()["value"]["versionId"]
    else:
        # Dải version không đọc được: bản này không bao giờ phục vụ được.
        broken = seed(project, "new secret text", version_range=("abc", "def"))
        draft_id, source_id = broken.version_id, broken.source_id
    for verb in ("submit", "approve"):
        api.step(project, verb, draft_id)
    with caplog.at_level(logging.DEBUG):
        response = api.step(project, "publish", draft_id, extra={"acceptUnmeasured": True})
    assert error(response) == (422, "index_failed")
    assert "secret" not in response.text + caplog.text
    assert bodies(engine, project) == ["old secret text"]
    assert api.version(project, draft_id)["status"] == "approved"


def test_refusal_codes_of_the_life_cycle(api, seed, member_project):
    project = member_project("p")
    draft = seed(project)
    assert error(api.step(project, "approve", draft.version_id)) == (409, "not_pending")
    api.step(project, "revoke", draft.version_id, extra={"reason": "outdated"})
    assert error(api.step(project, "submit", draft.version_id)) == (409, "revoked")


def test_share_makes_a_shared_draft_and_rights_takes_it_back(api, engine, seed, member_project):
    project = member_project("p")
    draft = seed(project)
    api.publish(project, draft.version_id)
    shared = api.step(project, "share", draft.version_id)
    assert shared.status_code == 200, shared.text
    copy_id = shared.json()["value"]["copyVersionId"]
    assert error(api.step(project, "share", draft.version_id)) == (409, "already_shared")
    api.publish(None, copy_id)
    other = member_project("other")
    assert bodies(engine, other) == ["alpha beta"]
    taken = api.on_source(project, "revoke", draft.source_id, extra={"reason": "rights"})
    assert taken.status_code == 200, taken.text
    assert bodies(engine, other) == []
    assert api.version(None, copy_id)["status"] == "revoked"


def routes(project, source_id, version_id):
    """Mọi route có id, cùng phương thức và body hợp lệ."""
    seen = {"revision": 1, "digest": "0" * 64}
    draft = seen | {"title": "t", "body": "b"}
    reason = seen | {"reason": "rights"}
    publish = seen | {"sourceRevision": 1}
    result = [
        ("get", f"sources/{source_id}", None, source_id),
        ("get", f"versions/{version_id}", None, version_id),
        ("post", f"sources/{source_id}/drafts", draft, source_id),
        ("post", f"sources/{source_id}/revoke", reason, source_id),
        ("post", f"versions/{version_id}/submit", seen, version_id),
        ("post", f"versions/{version_id}/approve", seen, version_id),
        ("post", f"versions/{version_id}/publish", publish, version_id),
        ("post", f"versions/{version_id}/revoke", reason, version_id),
    ]
    if project is not None:
        result.append(("post", f"versions/{version_id}/share", seen, version_id))
    return result


def answers(api, base_project, source_id, version_id, *, with_lists=False):
    result = []
    calls = routes(base_project, source_id, version_id)
    if with_lists:
        calls += [("get", "sources", None, ""), ("get", "proposals", None, "")]
    for method, path, body, object_id in calls:
        if method == "get":
            response = api.client.get(f"{url(base_project)}/{path}")
        else:
            response = api.post(base_project, path, body, object_id=object_id)
        answer = response.json()
        answer.pop("trace_id", None)
        result.append((response.status_code, answer))
    return result


def test_foreign_and_unknown_answer_the_same_on_every_route(api, seed, member_project, make_project):
    mine, stranger = member_project("mine"), make_project("stranger")
    theirs = seed(stranger)
    not_found = (404, {"code": "not_found", "message": "Not found"})
    missing = (404, {"code": "missing", "message": "The knowledge command was refused"})
    unknown = answers(api, mine, "nope", "nope")
    assert set((s, a["code"]) for s, a in unknown) == {(404, "not_found"), (404, "missing")}
    # Nguồn của project khác hỏi dưới project của mình.
    assert answers(api, mine, theirs.source_id, theirs.version_id) == unknown
    assert answers(api, None, theirs.source_id, theirs.version_id) == answers(api, None, "nope", "nope")
    # Project của người khác và project không tồn tại.
    real = answers(api, stranger, theirs.source_id, theirs.version_id, with_lists=True)
    assert real == answers(api, "nope", "nope", "nope", with_lists=True)
    assert real == [not_found] * len(real)
    assert missing in unknown


def test_manager_reads_own_projects_and_shared(api, seed, manager, make_project, engine):
    mine, stranger = make_project("mine"), make_project("stranger")
    own, theirs, common = seed(mine), seed(stranger), seed(None)
    manager(mine)
    assert api.source(mine, own.source_id)["source"]["sourceId"] == own.source_id
    assert api.version(None, common.version_id)["body"] == "alpha beta"
    assert api.client.get(f"{url(stranger)}/sources").status_code == 404
    assert api.client.get(f"{url(stranger)}/versions/{theirs.version_id}").status_code == 404
    assert api.client.get(f"{url(mine)}/versions/{theirs.version_id}").status_code == 404
    listed = api.client.get(f"{url(mine)}/sources").json()["items"]
    assert [item["sourceId"] for item in listed] == [own.source_id]


@pytest.mark.parametrize("role", ["manager", "owner"])
def test_commands_need_the_owner_and_membership(client, signed_in, app, engine, seed, make_project, role):
    project = make_project("p")
    draft = seed(project)
    api = Api(client, signed_in)
    seen = {"revision": 1, "digest": draft.digest}
    path = f"versions/{draft.version_id}/submit"
    if role == "manager":
        actor_id = uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(insert(t.actor).values(id=actor_id, kind="manager", name="m"))
            conn.execute(insert(t.project_member).values(project_id=project, actor_id=actor_id))
        app.dependency_overrides[require_actor] = lambda: Actor(id=actor_id, kind="manager")
        expected = (403, "owner_required")
        shared_expected = (404, "not_found")
    else:
        expected = shared_expected = None
    try:
        own = api.post(project, path, seen, object_id=draft.version_id)
        if expected:
            assert error(own) == expected
            common = seed(None)
            answer = api.post(
                None,
                f"versions/{common.version_id}/submit",
                seen | {"digest": common.digest},
                object_id=common.version_id,
            )
            assert error(answer) == shared_expected
            stranger = make_project("stranger")
            theirs = seed(stranger)
            foreign = api.post(
                stranger,
                f"versions/{theirs.version_id}/submit",
                seen | {"digest": theirs.digest},
                object_id=theirs.version_id,
            )
            assert error(foreign) == (404, "not_found")
        else:  # chủ không phải thành viên thì project như không tồn tại
            assert error(own) == (404, "not_found")
    finally:
        app.dependency_overrides.clear()


def lessons_artifact(engine, project, request_id, proposals, *, status="succeeded"):
    run, attempt = uuid.uuid4().hex, uuid.uuid4().hex
    content = {"lessons": [], "proposals": proposals}
    digest = hashlib.sha256(json.dumps(content).encode()).hexdigest()
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id=run,
                request_id=request_id,
                stage_id="learn",
                scope="request",
                revision=1,
                status=status,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id=attempt,
                stage_run_id=run,
                request_id=request_id,
                generation=1,
                policy_epoch=0,
            )
        )
        artifact_id = uuid.uuid4().hex
        conn.execute(
            insert(t.artifact).values(
                project_id=project,
                id=artifact_id,
                request_id=request_id,
                stage_run_id=run,
                attempt_id=attempt,
                kind="lessons",
                schema_version=1,
                scope="request",
                base_sha="a" * 40,
                snapshot_id="s",
                sha256=digest,
                blob_sha256=digest,
                size_bytes=1,
                media_type="application/json",
                producer="worker",
                content=content,
            )
        )
    return artifact_id


def test_proposals_of_accepted_lessons_only(api, engine, member_project, make_request, make_project):
    project, other = member_project("p"), make_project("other")
    request_id = make_request(project)
    lessons_artifact(engine, project, request_id, [{"target": "AGENTS.md", "change": "+ rule <b>"}])
    lessons_artifact(
        engine, project, request_id, [{"target": "skill", "change": "rejected"}], status="failed"
    )
    lessons_artifact(engine, other, make_request(other), [{"target": "x", "change": "foreign"}])
    body = api.client.get(f"{url(project)}/proposals").json()
    assert [(i["requestKey"], i["target"], i["change"]) for i in body["items"]] == [
        ("REQ-001", "AGENTS.md", "+ rule <b>")
    ]
    assert body["nextCursor"] is None


def test_origin_in_an_unreadable_project_says_only_that(
    api, engine, seed, make_project, manager, make_request
):
    mine, stranger = make_project("mine"), make_project("stranger")
    request_id = make_request(stranger)
    artifact = lessons_artifact(engine, stranger, request_id, [])
    common = seed(None)
    with engine.begin() as conn:
        conn.execute(
            insert(t.knowledge_origin).values(
                version_id=common.version_id,
                project_id=stranger,
                request_id=request_id,
                merge_sha=SHA,
                artifact_id=artifact,
            )
        )
    manager(mine)
    response = api.client.get(f"{url(None)}/sources/{common.source_id}")
    hidden = response.json()["origins"][1]
    assert hidden == {
        "versionId": common.version_id,
        "path": None,
        "requestKey": None,
        "mergeSha": None,
        "anotherProject": True,
    }
    assert SHA not in response.text and "REQ-001" not in response.text
    manager(stranger)
    shown = api.client.get(f"{url(None)}/sources/{common.source_id}").json()["origins"][1]
    assert (shown["requestKey"], shown["mergeSha"], shown["anotherProject"]) == ("REQ-001", SHA, False)


def test_copy_of_an_unreadable_parent_shows_no_parent(api, seed, member_project, manager, make_project):
    project = member_project("p")
    draft = seed(project)
    api.publish(project, draft.version_id)
    copy_id = api.step(project, "share", draft.version_id).json()["value"]["copyVersionId"]
    assert api.version(None, copy_id)["parentId"] == draft.version_id
    manager(make_project("elsewhere"))
    seen = api.version(None, copy_id)
    assert (seen["parentId"], seen["parentDiff"]) == (None, None)


def lines(hunks, kind):
    return [line["text"] for hunk in hunks for line in hunk["lines"] if line["kind"] == kind]


LONG = "\n".join(f"line {n}" for n in range(1000))


@pytest.mark.parametrize(
    ("old", "new", "added", "removed"),
    [
        ("a\nb", "a\nb\nc\nd", ["c", "d"], []),
        ("a\nb\nc", "a", [], ["b", "c"]),
        ("same\ntext", "same\ntext", [], []),
        (LONG, LONG.replace("line 500\n", "changed\n"), ["changed"], ["line 500"]),
    ],
    ids=["added", "removed", "equal", "thousand"],
)
def test_difference_to_parent_and_served(api, seed, member_project, old, new, added, removed):
    project = member_project("p")
    first = seed(project, old)
    api.publish(project, first.version_id)
    text = {"title": "T", "body": new}
    draft_id = api.on_source(project, "drafts", first.source_id, extra=text).json()["value"]["versionId"]
    detail = api.version(project, draft_id)
    assert detail["parentId"] == first.version_id
    for hunks in (detail["parentDiff"], detail["servedDiff"]):
        assert (lines(hunks, "added"), lines(hunks, "removed")) == (added, removed)
    if old == new:
        assert detail["parentDiff"] == []


def test_markup_and_control_characters_stay_text(api, seed, member_project):
    project = member_project("p")
    body = "<script>alert(1)</script>\n\x1b[31mred\x07\r\n\x0cpage"
    draft = seed(project, body)
    response = api.client.get(f"{url(project)}/versions/{draft.version_id}")
    assert response.headers["content-type"] == "application/json"
    assert response.json()["body"] == body
    nul = api.on_source(project, "drafts", draft.source_id, extra={"title": "T", "body": "se\x00cret"})
    assert nul.status_code == 422
    assert "cret" not in nul.text


def test_measured_digest_shows_its_newest_run(api, engine, seed, member_project, make_project, make_request):
    def add_run(project_id, digest):
        request_id = make_request(project_id)
        artifact_id = lessons_artifact(engine, project_id, request_id, [])
        with engine.connect() as conn:
            attempt = conn.scalar(select(t.artifact.c.attempt_id).where(t.artifact.c.id == artifact_id))
        origin = dict(project_id=project_id, request_id=request_id, attempt_id=attempt)
        return evaluation(engine, digest, verdict="failed", origin=origin)

    project, other = member_project("p"), make_project("other")
    draft = seed(project)
    add_run(other, draft.digest)
    assert api.version(project, draft.version_id)["measurement"]["state"] == "not_measured"
    run_id = add_run(project, draft.digest)
    measured = api.version(project, draft.version_id)["measurement"]
    assert measured == {"state": "measured", "runId": run_id, "verdict": "failed"}
    for verb in ("submit", "approve"):
        api.step(project, verb, draft.version_id)
    refused = api.step(project, "publish", draft.version_id, extra={"acceptUnmeasured": True})
    assert error(refused) == (422, "evaluation_not_passed")


def test_list_filters_and_pages(api, seed, member_project):
    project = member_project("p")
    drafts = [seed(project, f"body {n}", stacks=("python",) if n else ("java",)) for n in range(3)]
    api.step(project, "submit", drafts[1].version_id)
    api.publish(project, drafts[2].version_id)

    def ids(query):
        response = api.client.get(f"{url(project)}/sources?{query}")
        assert response.status_code == 200, response.text
        return [item["sourceId"] for item in response.json()["items"]]

    newest_first = [d.source_id for d in reversed(drafts)]
    assert ids("") == newest_first
    assert ids("waiting=true") == [drafts[1].source_id]
    assert ids("status=published") == [drafts[2].source_id]
    assert ids("kind=lesson") == []
    assert ids("stack=java") == [drafts[0].source_id]
    seen, cursor = [], ""
    while True:
        body = api.client.get(f"{url(project)}/sources?limit=1{cursor}").json()
        seen += [item["sourceId"] for item in body["items"]]
        if body["nextCursor"] is None:
            break
        cursor = f"&cursor={body['nextCursor']}"
    assert seen == newest_first
    assert api.client.get(f"{url(project)}/sources?cursor=bad").status_code == 422


def test_snapshot_counts_waiting_knowledge_apart_from_gates(api, seed, member_project):
    project = member_project("p")
    drafts = [seed(project, f"body {n}") for n in range(4)]
    seed(None)
    for draft in drafts[:3]:
        api.step(project, "submit", draft.version_id)
    api.step(project, "approve", drafts[0].version_id)
    snapshot = api.client.get(f"/api/v1/projects/{project}/snapshot").json()
    assert snapshot["knowledgeWaiting"] == {"pending": 2, "approved": 1}
    assert snapshot["gates"] == []


def test_very_long_texts_are_shown_as_replaced_instead_of_compared():
    old, new = "\n" * 50_000, "\n" * 50_000 + "end"
    started = time.monotonic()
    (hunk,) = line_hunks(old, new)
    assert time.monotonic() - started < 5
    assert [sum(line.kind == kind for line in hunk.lines) for kind in ("removed", "added")] == [50_001] * 2
    assert line_hunks(old, old) == ()


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("mode", ["off", "on"])
def test_source_list_says_whether_retrieval_is_on(api, app, member_project, shared, mode):
    project = member_project("p")
    app.state.settings = app.state.settings.model_copy(update={"knowledge": mode})
    response = api.client.get(f"{url(None if shared else project)}/sources")
    assert response.json()["retrieval"] == mode


def test_retrieval_reads_owner_change_without_restart(api, app, signed_in):
    app.state.settings = app.state.settings.model_copy(update={"knowledge": "on"})
    path = "/api/v1/knowledge/sources"
    assert api.client.get(path).json()["retrieval"] == "on"
    setting = "/api/v1/settings/knowledge"
    response = api.client.post(
        setting,
        json={"value": "off", "revision": 0},
        headers=signed_in
        | {"Idempotency-Key": "retrieval-off", "If-Match": api.client.get(setting).headers["etag"]},
    )
    assert response.status_code == 200
    assert api.client.get(path).json()["retrieval"] == "off"


def test_retrieval_view_respects_certified_agent_version(api, app):
    from types import SimpleNamespace

    app.state.settings = app.state.settings.model_copy(update={"knowledge": "on"})
    app.state.agent_bundle = SimpleNamespace(knowledge="off")
    assert api.client.get("/api/v1/knowledge/sources").json()["retrieval"] == "off"
