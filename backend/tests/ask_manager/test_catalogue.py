import json

from aegisflow.ask_manager import catalogue
from aegisflow.ask_manager.access import resolve


def test_descriptions_are_stable_and_hide_owner_tools(engine, owner, member_project):
    member_project("A")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    first = catalogue.described(scope)
    assert json.dumps(first) == json.dumps(catalogue.described(scope))
    assert len(json.dumps(first)) < 6000
    manager = scope.model_copy(update={"is_owner": False})
    assert not {"accounts_status", "agent_config", "evaluations"} & {
        x["name"] for x in catalogue.described(manager)
    }


def test_validation_scope_and_revocation(engine, owner, member_project, make_project, make_request, tmp_path):
    from sqlalchemy import delete

    from aegisflow.db import tables as t

    project = member_project("Visible")
    make_request(project)
    foreign = make_project("Foreign")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    context = catalogue.Context(scope, None, None, "UTC", tmp_path, None)
    for args in (
        [],
        4,
        {"extra": 1},
        {"days": 0},
        {"days": "7"},
        {"days": 7, "x": "a" * 5000},
        {"key": "\x00"},
    ):
        assert catalogue.run(engine, context, "list_decisions", args).refused == "invalid_args"
    assert catalogue.run(engine, context, "missing", {}).refused == "unknown_tool"
    assert catalogue.run(engine, context, "list_failures", {"project_id": foreign}).refused == "not_found"
    assert catalogue.run(engine, context, "list_failures", {"project_id": "invented"}).refused == "not_found"
    before = catalogue.run(engine, context, "list_requests", {})
    assert before.result is not None and len(before.result.rows) == 1
    with engine.begin() as conn:
        conn.execute(delete(t.project_member).where(t.project_member.c.project_id == project))
    outcome = catalogue.run(engine, context, "list_requests", {})
    assert outcome.result is not None and not outcome.result.rows


def test_read_only_and_timeout(engine, owner, member_project, tmp_path, monkeypatch):
    import time

    from sqlalchemy import text

    member_project("Visible")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    context = catalogue.Context(scope, None, None, "UTC", tmp_path, None)

    def write(conn, context, args, now):
        conn.execute(text("CREATE TABLE forbidden_catalogue_test (id integer)"))

    def wait(conn, context, args, now):
        conn.execute(text("SELECT pg_sleep(10)"))

    for function in (write, wait):
        monkeypatch.setattr(
            catalogue,
            "ENTRIES",
            (catalogue.Entry("probe", "Use to test.", catalogue.EmptyArgs, False, function),),
        )
        start = time.monotonic()
        assert catalogue.run(engine, context, "probe", {}).refused == "database_error"
        if function is wait:
            assert 4 <= time.monotonic() - start < 9
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('forbidden_catalogue_test')")) is None


def test_all_entries_and_manager_permissions(
    engine, owner, member_project, make_request, client, settings, tmp_path
):
    from pathlib import Path

    from sqlalchemy import insert

    from aegisflow.context import agent_versions as av
    from aegisflow.db import tables as t
    from aegisflow.orchestration.registry import load_registry

    project = member_project("Catalogue")
    make_request(project)
    root = Path(__file__).resolve().parents[3]
    bundle = av.installed_bundle(root, settings)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        conn.execute(insert(t.actor).values(id="catalogue-manager", kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id="catalogue-manager"))
        scope = resolve(conn, owner, None)
        manager = resolve(conn, "catalogue-manager", None)
    context = catalogue.Context(scope, load_registry(root), client.app.state, "UTC", tmp_path, bundle)
    arguments = {
        "get_request": {"key": "missing"},
        "get_run": {"key": "missing", "run_no": 1},
        "search_library": {"text": "test"},
    }
    for entry in catalogue.ENTRIES:
        outcome = catalogue.run(engine, context, entry.name, arguments.get(entry.name, {}))
        if entry.name == "evaluations":
            assert outcome.refused == "not_found"
        elif entry.name == "search_library":
            assert outcome.refused is None
        else:
            assert outcome.result is not None, entry.name
    manager_context = catalogue.Context(manager, context.registry, context.state, "UTC", tmp_path, bundle)
    for name in ("accounts_status", "agent_config", "evaluations"):
        assert catalogue.run(engine, manager_context, name, {}).refused == "not_found"


def test_broken_function_is_a_code_and_leaks_nothing(
    engine, owner, member_project, tmp_path, monkeypatch, caplog
):
    member_project("Visible")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    context = catalogue.Context(scope, None, None, "UTC", tmp_path, None)

    def broken(error):
        def call(conn, context, args, now):
            raise error("private words")

        return call

    for error in (KeyError, ValueError, RuntimeError):
        entry = catalogue.Entry("probe", "Use to test.", catalogue.EmptyArgs, False, broken(error))
        monkeypatch.setattr(catalogue, "ENTRIES", (entry,))
        assert catalogue.run(engine, context, "probe", {}) == catalogue.Outcome(refused="unavailable")
    assert "KeyError" in caplog.text and "private words" not in caplog.text
