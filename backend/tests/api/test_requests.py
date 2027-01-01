import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, insert, select

from aegisflow.admin import cli
from aegisflow.db import tables
from tests.context.test_agent_versions import product as product

COOKIE = "__Host-aegisflow"


@pytest.fixture
def project(member_project, bind_repository) -> str:
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


def post(client, headers, project_id, body, key=None):
    return client.post(
        f"/api/v1/projects/{project_id}/requests",
        content=body if isinstance(body, (str, bytes)) else None,
        json=None if isinstance(body, (str, bytes)) else body,
        headers=headers | {"Idempotency-Key": key or uuid.uuid4().hex, "Content-Type": "application/json"},
    )


def create(client, headers, project_id, key=None, **body):
    payload = {"title": "Sửa ghi chú", "workflow": "feature", "touchesUi": False} | body
    return post(client, headers, project_id, payload, key)


def rows(db, table):
    db.rollback()
    return db.execute(select(table)).all()


def assert_blocked(response, reason):
    body = response.json()
    assert (response.status_code, body["kind"], body["code"], body["reasons"]) == (
        422,
        "blocked",
        "blocked",
        [reason],
    ), body
    assert set(body) == {"kind", "code", "reasons", "message", "trace_id"}


def test_submitted_request_is_planning_with_one_event_and_outbox(client, db, owner, signed_in, project):
    response = create(client, signed_in, project, description="  Chi tiết  ", title="  Sửa  ")
    assert (response.status_code, response.json()) == (201, {"kind": "recorded", "value": {"key": "REQ-001"}})
    [request] = rows(db, tables.request)
    assert (request.title, request.description, request.status, request.draft) == (
        "Sửa",
        "Chi tiết",
        "planning",
        False,
    )
    assert (request.touches_ui, request.touches_backend, request.has_approved_baseline) == (
        False,
        True,
        False,
    )
    assert request.created_at == request.updated_at == datetime(2026, 1, 1, tzinfo=UTC)
    [event] = rows(db, tables.event)
    assert (event.type, event.stream_seq, event.actor_id) == ("create", 1, owner)
    assert event.payload == {
        "actor": "owner",
        "at": "2026-01-01T00:00:00+00:00",
        "requestId": request.id,
    }
    [message] = rows(db, tables.outbox)
    assert (message.topic, message.dedupe_key) == ("request.submitted", f"request.submitted:{request.id}")
    assert message.payload == {"request_id": request.id}


def test_draft_keeps_flags_and_queues_nothing(client, db, signed_in, project):
    response = create(
        client,
        signed_in,
        project,
        draft=True,
        touchesUi=True,
        touchesBackend=True,
        hasApprovedBaseline=True,
        description="   ",
    )
    assert response.status_code == 201
    [request] = rows(db, tables.request)
    assert (request.draft, request.description) == (True, None)
    assert (request.touches_ui, request.touches_backend, request.has_approved_baseline) == (True, True, True)
    assert rows(db, tables.outbox) == []
    assert [event.type for event in rows(db, tables.event)] == ["create"]


def test_request_keys_are_unique_under_concurrency(client, db, signed_in, project):
    with ThreadPoolExecutor(20) as pool:
        responses = list(pool.map(lambda _: create(client, signed_in, project), range(20)))
    assert [r.status_code for r in responses] == [201] * 20
    assert sorted(r.json()["value"]["key"] for r in responses) == [f"REQ-{n:03d}" for n in range(1, 21)]
    assert sorted(event.stream_seq for event in rows(db, tables.event)) == list(range(1, 21))


def test_next_key_follows_the_highest_number(client, signed_in, project, make_request):
    make_request(project, key="REQ-999")
    assert create(client, signed_in, project).json()["value"] == {"key": "REQ-1000"}
    assert create(client, signed_in, project).json()["value"] == {"key": "REQ-1001"}


@pytest.mark.parametrize(
    ("binding", "reason"),
    [
        (None, "clone_required"),
        ({"clone_path": None}, "clone_required"),
        ({"status": "clone_failed"}, "clone_required"),
        ({"permissions": {"can_read": None}}, "read_required"),
        ({"permissions": {"can_read": False}}, "read_required"),
        ({"status": "disabled"}, "repository_disabled"),
        ({"status": "archived", "archived_at": datetime(2026, 1, 1, tzinfo=UTC)}, "repository_disabled"),
    ],
)
def test_create_requires_ready_repository_unless_draft(
    client, db, signed_in, member_project, bind_repository, binding, reason
):
    project_id = member_project("alpha")
    if binding is not None:
        bind_repository(project_id, **binding)
    assert_blocked(create(client, signed_in, project_id), reason)
    assert rows(db, tables.request) == []
    draft = create(client, signed_in, project_id, draft=True)
    if reason == "repository_disabled":
        assert_blocked(draft, reason)
    else:
        assert draft.status_code == 201


def test_live_binding_wins_over_an_archived_one(client, signed_in, project, bind_repository):
    bind_repository(project, status="archived", archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert create(client, signed_in, project).status_code == 201


@pytest.mark.parametrize("title", ["Sửa <b>ghi chú</b>", "a" * 200])
def test_title_is_stored_verbatim(client, db, signed_in, project, title):
    assert create(client, signed_in, project, title=title).status_code == 201
    assert [request.title for request in rows(db, tables.request)] == [title]


def test_byte_order_marks_are_trimmed_like_javascript(client, db, signed_in, project):
    response = create(client, signed_in, project, title="\ufeff Sửa \ufeff", description=" \ufeff ")
    assert response.status_code == 201
    assert [(r.title, r.description) for r in rows(db, tables.request)] == [("Sửa", None)]


@pytest.mark.parametrize("title", ["", "   ", "\ufeff", "a" * 201, "a\x00b"])
def test_invalid_title(client, db, signed_in, project, title):
    assert_blocked(create(client, signed_in, project, title=title), "invalid_title")
    assert rows(db, tables.request) == []


@pytest.mark.parametrize("description", ["a" * 10_001, "a\x00b"])
def test_invalid_description(client, db, signed_in, project, description):
    assert_blocked(create(client, signed_in, project, description=description), "invalid_description")
    assert rows(db, tables.request) == []


def test_longest_description_is_accepted(client, signed_in, project):
    assert create(client, signed_in, project, description="a" * 10_000).status_code == 201


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"workflow": "nope"}, "unknown_workflow"),
        ({"workflow": "ui-feature", "touchesUi": False}, "missing_ui_task"),
    ],
)
def test_workflow_rules(client, db, signed_in, project, body, reason):
    assert_blocked(create(client, signed_in, project, **body), reason)
    assert rows(db, tables.request) == []


@pytest.mark.parametrize(
    "body",
    [
        '{"title": "SECRET',
        '"SECRET"',
        {"title": "SECRET"},
        {"title": 7, "workflow": "feature", "touchesUi": False},
        {"title": "t", "workflow": "feature", "touchesUi": "SECRET"},
        {"title": "t", "workflow": "feature", "touchesUi": False, "SECRET": 1},
        '{"title": "SECRET\\ud800", "workflow": "feature", "touchesUi": false}',
    ],
)
def test_malformed_body_is_refused_without_echo(client, db, signed_in, project, body):
    response = post(client, signed_in, project, body)
    assert response.status_code == 422
    assert set(response.json()) == {"code", "message", "trace_id"}
    assert response.json()["code"] == "invalid_request"
    assert "SECRET" not in response.text
    assert rows(db, tables.request) == []


def test_project_of_someone_else_looks_missing(client, signed_in, make_project):
    foreign = create(client, signed_in, make_project("foreign"), draft=True)
    missing = create(client, signed_in, "missing", draft=True)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "not_found"


def test_manager_actor_cannot_create_sessions_or_requests(
    client, db, engine, settings, clock, owner, project
):
    manager, token = uuid.uuid4().hex, uuid.uuid4().hex
    headers = {"Origin": settings.console_origin}
    with engine.begin() as conn:
        conn.execute(insert(tables.actor).values(id=manager, kind="manager", name="manager"))
        conn.execute(insert(tables.project_member).values(project_id=project, actor_id=manager))
    # Không có mật khẩu nào đăng nhập thành manager.
    login = client.post("/api/v1/session", json={"password": "manager"}, headers=headers)
    assert login.status_code == 401
    assert rows(db, tables.session) == []
    # Kể cả khi có phiên chèn thẳng vào DB, lệnh ghi vẫn bị từ chối.
    with engine.begin() as conn:
        conn.execute(
            insert(tables.session).values(
                token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                actor_id=manager,
                created_at=clock.now,
                last_seen_at=clock.now,
                expires_at=datetime(2027, 1, 1, tzinfo=UTC),
            )
        )
    client.cookies.set(COOKIE, token)
    csrf = client.get("/api/v1/session").json()["csrfToken"]
    response = create(client, headers | {"X-CSRF-Token": csrf}, project)
    assert (response.status_code, response.json()["code"]) == (403, "owner_required")
    assert rows(db, tables.request) == []


@pytest.fixture
def environment(monkeypatch, database_url, tmp_path):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))


def test_project_create_makes_a_usable_project(client, db, owner, signed_in, environment, capsys):
    assert cli.main(["project-create", "--name", "Dự án"]) == 0
    project_id = capsys.readouterr().out.strip()
    assert [(p.id, p.name) for p in rows(db, tables.project)] == [(project_id, "Dự án")]
    assert [(m.project_id, m.actor_id) for m in rows(db, tables.project_member)] == [(project_id, owner)]
    assert [(c.project_id, c.last_seq) for c in rows(db, tables.stream_counter)] == [(project_id, 0)]
    [audit] = rows(db, tables.audit_log)
    assert (audit.actor_id, audit.project_id, audit.action) == (owner, project_id, "project.create")
    assert create(client, signed_in, project_id, draft=True).status_code == 201


def test_project_create_without_an_owner_exits_3(db, environment, capsys):
    assert cli.main(["project-create", "--name", "x"]) == 3
    assert capsys.readouterr().out == ""
    assert db.scalar(select(func.count()).select_from(tables.project)) == 0


def test_project_create_refuses_a_blank_name(db, owner, environment):
    assert cli.main(["project-create", "--name", "  "]) == 2
    assert rows(db, tables.project) == []


def test_route_pin_survives_rule_replacement(client, db, signed_in, project, app, engine, owner, product):
    from aegisflow.context import agent_versions as av
    from aegisflow.orchestration.route_rules import cli_order, rules_for

    bundle = av.installed_bundle(*product)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    assert create(client, signed_in, project, draft=True).status_code == 201
    [old] = rows(db, tables.request)
    changed_bundle = av.apply_changes(bundle, av.Changes(cli_order={"developer": ("claude", "codex")}))
    with engine.begin() as conn:
        av.save(conn, changed_bundle, "edited", bundle.version)
        conn.execute(
            insert(tables.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=changed_bundle.version,
                subject={},
                action="activate",
                profile="linux",
                reason="test",
                actor_id=owner,
                command_key="rules",
            )
        )
    assert create(client, signed_in, project, draft=True).status_code == 201
    old, new = sorted(rows(db, tables.request), key=lambda row: row.key)
    assert cli_order(rules_for(old, app.state.registry.route_rules), "developer") == ("codex", "claude")
    assert cli_order(rules_for(new, app.state.registry.route_rules), "developer") == ("claude", "codex")
    assert old.agent_version == bundle.version and new.agent_version == changed_bundle.version


def test_old_request_is_pinned_once_under_concurrent_locks(engine, db, project, make_request, app):
    from threading import Barrier

    from aegisflow.orchestration.route_rules import pin_rules

    request_id = make_request(project)
    rules = app.state.registry.route_rules
    barrier = Barrier(2, timeout=10)

    def pin():
        with engine.begin() as conn:
            barrier.wait()
            row = conn.execute(
                select(tables.request).where(tables.request.c.id == request_id).with_for_update()
            ).one()
            return pin_rules(conn, row, rules).version

    with ThreadPoolExecutor(2) as pool:
        versions = list(pool.map(lambda _: pin(), range(2)))
    assert versions == [rules.version, rules.version]
    [row] = rows(db, tables.request)
    assert row.route_rule_version == rules.version
    assert row.route_rules == rules.model_dump(mode="json")


@pytest.fixture
def versioned(app, engine, product, owner):
    from aegisflow.context import agent_versions as av
    from tests.context.test_agent_versions import row

    root, config = product
    bundle = av.installed_bundle(root, config)
    base = av.load(row(bundle))
    stage = next(iter(base.config.prompts))
    role = base.registry.stages[stage].role
    assert base.registry.route_rules is not None
    current = base.registry.route_rules.roles[role].cli
    edited = av.apply_changes(bundle, av.Changes(cli_order={role: tuple(reversed(current))}))
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        av.save(conn, edited, "edited", bundle.version)
        conn.execute(
            insert(tables.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=edited.version,
                subject={},
                action="activate",
                profile="linux",
                reason="test",
                actor_id=owner,
                command_key="1",
            )
        )
    app.state.agent_bundle = bundle
    return bundle, edited


@pytest.mark.parametrize("draft", [False, True])
def test_creation_pins_active_edited_rules(client, signed_in, project, versioned, db, draft):
    from aegisflow.context import agent_versions as av
    from tests.context.test_agent_versions import row

    _, edited = versioned
    assert create(client, signed_in, project, draft=draft).status_code == 201
    [created] = rows(db, tables.request)
    rules = av.load(row(edited)).registry.route_rules
    assert rules is not None
    assert created.agent_version == edited.version
    assert created.route_rules == rules.model_dump(mode="json")
    assert created.route_rule_version == rules.version


def test_creation_pointer_moved_leaves_no_row(client, signed_in, project, versioned, engine, db, monkeypatch):
    from aegisflow.context import agent_pins

    bundle, _ = versioned
    original = agent_pins.prepare

    def move(*args):
        loaded = original(*args)
        with engine.begin() as conn:
            conn.execute(
                insert(tables.evaluation_version).values(
                    scope="global",
                    revision=2,
                    subject_version=bundle.version,
                    subject={},
                    action="rollback",
                    profile="linux",
                    reason="test",
                    command_key="2",
                    actor_id=conn.scalar(select(tables.actor.c.id)),
                )
            )
        return loaded

    monkeypatch.setattr(agent_pins, "prepare", move)
    response = create(client, signed_in, project)
    assert response.status_code == 409 and response.json()["code"] == "agent_version_changed"
    assert rows(db, tables.request) == []


def test_creation_corrupt_snapshot_is_conflict(client, signed_in, project, versioned, engine, db):
    from sqlalchemy import text

    _, edited = versioned
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE agent_snapshot DISABLE TRIGGER USER"))
        conn.execute(
            tables.agent_snapshot.update()
            .where(tables.agent_snapshot.c.version == edited.version)
            .values(content={})
        )
        conn.execute(text("ALTER TABLE agent_snapshot ENABLE TRIGGER USER"))
    response = create(client, signed_in, project)
    assert response.status_code == 409 and response.json()["code"] == "snapshot_corrupt"
    assert rows(db, tables.request) == []


def test_creation_resolves_workflow_from_snapshot(client, signed_in, project, versioned, app, db):
    _, edited = versioned
    app.state.registry = app.state.registry.model_copy(update={"workflows": {}})
    assert create(client, signed_in, project, draft=True).status_code == 201
    [created] = rows(db, tables.request)
    assert created.workflow == "feature" and created.agent_version == edited.version


def test_request_list_uses_pinned_registry_once(
    client, signed_in, project, versioned, engine, make_request, monkeypatch
):
    from sqlalchemy import event, update

    from aegisflow.api import request_views
    from aegisflow.context import agent_versions as av
    from tests.context.test_agent_versions import row

    _, edited = versioned
    requests = [make_request(project) for _ in range(3)]
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id.in_(requests))
            .values(agent_version=edited.version)
        )
    seen, queries = [], []
    original = request_views.request_view

    def capture(row, registry, *args):
        seen.append(registry.digest)
        return original(row, registry, *args)

    def count(conn, cursor, statement, parameters, context, executemany):
        if "from agent_snapshot" in statement.lower():
            queries.append(statement)

    av.clear_cache()
    monkeypatch.setattr(request_views, "request_view", capture)
    event.listen(engine, "before_cursor_execute", count)
    try:
        response = client.get(f"/api/v1/projects/{project}/requests")
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert response.status_code == 200
    assert seen == [av.load(row(edited)).registry.digest] * 3
    assert len(queries) == 1


def test_list_reads_three_versions_with_one_snapshot_query(
    client, signed_in, project, product, app, engine, make_request, monkeypatch
):
    from sqlalchemy import event, update

    from aegisflow.api import request_views
    from aegisflow.context import agent_versions as av

    installed = av.installed_bundle(*product)
    stage = next(iter(av.materialize(installed).config.prompts))
    edited = [av.apply_changes(installed, av.Changes(token_limit={stage: value})) for value in (1111, 2222)]
    bundles = (installed, *edited)
    with engine.begin() as conn:
        av.save(conn, installed, "installed", installed.version)
        for bundle in edited:
            av.save(conn, bundle, "edited", installed.version)
        expected = {}
        for bundle in bundles * 2:
            request = make_request(project)
            conn.execute(
                update(tables.request)
                .where(tables.request.c.id == request)
                .values(agent_version=bundle.version)
            )
            expected[request] = bundle.version
        unpinned = make_request(project)
    seen, queries = {}, []
    original = request_views.request_view

    def capture(row, registry, *args):
        seen[row.id] = registry
        return original(row, registry, *args)

    def count(conn, cursor, statement, parameters, context, executemany):
        if "from agent_snapshot" in statement.lower():
            queries.append(statement)

    monkeypatch.setattr(request_views, "request_view", capture)
    av.clear_cache()
    event.listen(engine, "before_cursor_execute", count)
    try:
        assert client.get(f"/api/v1/projects/{project}/requests").status_code == 200
        assert len(queries) == 1
        assert client.get(f"/api/v1/projects/{project}/requests").status_code == 200
        assert len(queries) == 1  # lần sau đọc từ bộ nhớ của tiến trình
    finally:
        event.remove(engine, "before_cursor_execute", count)
    limits = {installed.version: None, edited[0].version: 1111, edited[1].version: 2222}
    for request, version in expected.items():
        if limits[version] is not None:
            assert seen[request].stages[stage].budget.max_tokens == limits[version]
    assert seen[unpinned].digest == app.state.registry.digest


@pytest.mark.parametrize("choice", ["auto", "always", "skip"])
def test_design_choice_is_recorded_without_deciding_scope(client, db, signed_in, project, choice):
    response = create(client, signed_in, project, designChoice=choice, draft=True)
    assert response.status_code == 201
    [request] = rows(db, tables.request)
    assert (request.design_choice, request.design_scope) == (choice, None)


def _bare_tree(tmp_path, files):
    import zlib

    root = tmp_path / "repository.git"
    (root / "objects").mkdir(parents=True)
    (root / "refs" / "heads").mkdir(parents=True)
    (root / "HEAD").write_text("ref: refs/heads/main\n")
    (root / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = true\n")

    def obj(kind, data):
        raw = f"{kind} {len(data)}\0".encode() + data
        oid = hashlib.sha1(raw).hexdigest()
        directory = root / "objects" / oid[:2]
        directory.mkdir(exist_ok=True)
        (directory / oid[2:]).write_bytes(zlib.compress(raw))
        return bytes.fromhex(oid)

    tree = b"".join(
        b"100644 " + name.encode() + b"\0" + obj("blob", value.encode())
        for name, value in sorted(files.items())
    )
    tree_id = obj("tree", tree).hex()
    commit = (
        f"tree {tree_id}\nauthor Test <test@example.invalid> 0 +0000\n"
        f"committer Test <test@example.invalid> 0 +0000\n\ntest\n"
    ).encode()
    return root, obj("commit", commit).hex()


@pytest.mark.parametrize(
    ("workflow", "choice", "expected"),
    [
        ("feature", "skip", "design_skip_requires_code"),
        ("ui-feature", "skip", "design_skip_requires_code"),
        ("refactor", "skip", "design_skip_requires_code"),
        ("bugfix", "auto", "empty_repository_use_feature"),
        ("small-change", "auto", "empty_repository_use_feature"),
        ("feature", "auto", None),
        ("feature", "always", None),
    ],
)
def test_empty_repository_choices(
    client, signed_in, member_project, bind_repository, tmp_path, workflow, choice, expected
):
    root, commit = _bare_tree(
        tmp_path,
        {
            "README.md": "hello",
            "package.json": "{}",
            "vite.config.ts": "export default {}",
            "settings.py": "DEBUG = False",
        },
    )
    project = member_project("empty")
    bind_repository(project, clone_path=str(root), remote_sha=commit)
    response = create(
        client, signed_in, project, workflow=workflow, designChoice=choice, touchesUi=workflow == "ui-feature"
    )
    if expected:
        assert_blocked(response, expected)
    else:
        assert response.status_code == 201


def test_skip_allowed_with_code_in_pinned_commit(
    client, signed_in, member_project, bind_repository, tmp_path
):
    root, commit = _bare_tree(tmp_path, {"app.py": "print(1)", "README.md": "hello"})
    project = member_project("code")
    bind_repository(project, clone_path=str(root), remote_sha=commit)
    assert create(client, signed_in, project, designChoice="skip").status_code == 201


def test_design_choice_defaults_for_every_workflow_but_only_design_workflows_use_it(
    client, db, signed_in, project
):
    assert create(client, signed_in, project).status_code == 201
    assert create(client, signed_in, project, workflow="bugfix").status_code == 201
    requests = {item.workflow: item for item in rows(db, tables.request)}
    assert (requests["feature"].design_choice, requests["feature"].design_scope) == ("auto", None)
    assert (requests["bugfix"].design_choice, requests["bugfix"].design_scope) == ("auto", None)


def test_unknown_commit_leaves_decision_for_worker(
    client, db, signed_in, member_project, bind_repository, tmp_path
):
    root, _ = _bare_tree(tmp_path, {"README.md": "hello"})
    project = member_project("unknown")
    bind_repository(project, clone_path=str(root), remote_sha="f" * 40)
    response = create(client, signed_in, project, designChoice="skip")
    assert response.status_code == 201
    [request] = rows(db, tables.request)
    assert (request.design_choice, request.design_scope) == ("skip", None)
