from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

from sqlalchemy import select, update

from aegisflow.ask_manager import access, catalogue, history
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.db import tables as t
from aegisflow.orchestration import worker
from aegisflow.orchestration.registry import load_registry
from tests.ask_manager.test_jobs import question as question


def test_context_without_config(engine, settings, owner, member_project, make_request):
    from aegisflow.ask_manager.service import ask_cycle

    root = Path(__file__).resolve().parents[3]
    project = member_project("Context")
    make_request(project)
    cycle = ask_cycle(engine, settings, load_registry(root), None, None, root, "worker")
    with engine.connect() as conn:
        scope = access.resolve(conn, owner, None)
    context = replace(cast(Answerer, cycle.answer).context, scope=scope)
    result = catalogue.run(engine, context, "list_requests", {}).result
    assert result is not None and result.rows
    assert catalogue.run(engine, context, "system_status", {}).result is not None
    assert catalogue.run(engine, context, "agent_config", {}).refused == "unavailable"
    assert cycle.worker_id == "worker"


def test_tick_prunes_and_isolates_failure(engine, question, monkeypatch, caplog):
    question()
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(expires_at=datetime.now(UTC) - timedelta(days=1)))
    service = worker.WorkerService(engine, MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")
    service._next_probe = service._next_redelivery = service._next_statistics = float("inf")
    calls = []
    for name in ("_beat", "_repositories", "_relay", "_library", "_fairness"):
        monkeypatch.setattr(service, name, lambda: calls.append("other"))
    service.tick()
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_conversation.c.id)) is None
    service._next_library = 0

    def broken(*args):
        raise ValueError("private detail")

    monkeypatch.setattr(history, "prune", broken)
    calls.clear()
    service.tick()
    assert len(calls) == 5
    assert "maintenance prune ValueError" in caplog.text
    assert "private detail" not in caplog.text


def test_cycle_real_tls_reads_credential_and_saves_sources(
    engine, settings, owner, member_project, make_request, tmp_path, monkeypatch, caplog
):
    import json
    import socket
    from uuid import uuid4

    from sqlalchemy import insert

    from aegisflow.ask_manager import jobs, output, provider
    from aegisflow.ask_manager.service import ask_cycle
    from aegisflow.runtime.accounts import add_local_account
    from aegisflow.runtime.provider_egress import Trust
    from tests.runtime.test_provider_egress import tls_server

    original = socket.socket.connect

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise AssertionError("external connect")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    project = member_project("Service")
    request = make_request(project)
    secret = "fake-" + uuid4().hex
    account = add_local_account(engine, tmp_path, "openai", "Fake", secret)
    settings = settings.model_copy(update={"data_dir": tmp_path, "codex_model_cheap": "cheap"})
    with tls_server(tmp_path) as (server, ca, received, _, _):
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == account)
                .values(custom_origin=f"https://provider.test:{server.server_port}", api_path="/v1")
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=account,
                    model="cheap",
                    status="available",
                    source="fake",
                    checked_at=datetime.now(UTC),
                )
            )
            asked = history.start(
                conn,
                owner,
                uuid4().hex,
                project,
                "manager",
                history.NewQuestion(text="List requests", kind="chat", language="en"),
            )
        root = Path(__file__).resolve().parents[3]
        cycle = ask_cycle(engine, settings, load_registry(root), None, None, root, "worker")
        answers = iter(
            (
                {"call": [{"name": "list_requests", "args": {}}]},
                {"blocks": [{"kind": "table", "result": 0}]},
            )
        )

        def call(*args, **kwargs):
            value = {
                "id": uuid4().hex,
                "model": "cheap",
                "object": "response",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(next(answers))}],
                    }
                ],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            }
            raw = json.dumps(value).encode()
            raw_response = (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(raw)).encode()
                + b"\r\n\r\n"
                + raw
            )
            setattr(server, "raw_response", raw_response)  # noqa: B010
            return provider.call(
                *args,
                **kwargs,
                trust=Trust(("127.0.0.1",), str(ca)),
                resolver=lambda host, port, *a, **kw: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
                ],
            )

        cast(Answerer, cycle.answer).call = call
        claimed = jobs.claim(engine, cycle.worker_id)
        assert claimed is not None
        cycle._answer(claimed, lambda: False)
        with engine.connect() as conn:
            row = conn.execute(select(t.ask_question).where(t.ask_question.c.id == asked.question_id)).one()
            assert row.state == "done"
            assert output.StoredAnswer.model_validate(row.answer).results[0].rows
            assert conn.scalar(select(t.ask_source.c.source_id)) == request
            assert sum(conn.scalars(select(t.ask_call.c.spent_tokens))) == 12
            for table in (item for item in t.metadata.sorted_tables if item.name.startswith("ask_")):
                safe = secret not in repr(conn.execute(select(table)).all())
                assert safe
        assert len(received) == 2
        safe_log = secret not in caplog.text
        assert safe_log


def test_all_read_functions_with_worker_context(engine, settings, owner, member_project, make_request):
    from aegisflow.ask_manager.service import ask_cycle
    from aegisflow.context import agent_versions
    from aegisflow.context.config import load_context_config

    root = Path(__file__).resolve().parents[3]
    registry = load_registry(root)
    project = member_project("Tools")
    make_request(project)
    config = load_context_config(root, registry, settings.parsed_skill_roots())
    bundle = agent_versions.installed_bundle(root, settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        scope = access.resolve(conn, owner, None)
    arguments = {
        "get_request": {"key": "missing"},
        "get_run": {"key": "missing", "run_no": 1},
        "search_library": {"text": "test"},
    }
    for configured in (True, False):
        cycle = ask_cycle(
            engine,
            settings,
            registry,
            config if configured else None,
            bundle if configured else None,
            root,
            "worker",
        )
        context = replace(cast(Answerer, cycle.answer).context, scope=scope)
        for entry in catalogue.ENTRIES:
            outcome = catalogue.run(engine, context, entry.name, arguments.get(entry.name, {}))
            if entry.name == "search_library":
                assert outcome.refused is None
            elif entry.name == "evaluations":
                assert outcome.refused in ("not_found", "unavailable")
            elif entry.name == "agent_config" and not configured:
                assert outcome.refused == "unavailable"
            else:
                assert outcome.result is not None, entry.name
            if entry.name == "system_status" and configured:
                assert outcome.result is not None
                reasons = {row[0]: row[3] for row in outcome.result.rows}
                assert "source_unavailable" not in reasons.values()
                assert reasons["rules_skills"] != "not_configured"
                assert context.state.subject is not None


def test_once_does_not_start_ask_thread(monkeypatch):
    import asyncio

    cycle = MagicMock()
    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", ask_cycle=cycle
    )
    monkeypatch.setattr(service, "tick", lambda: 0)
    monkeypatch.setattr(asyncio, "run", lambda coroutine: coroutine.close())
    service.run(True)
    cycle.run.assert_not_called()


def test_cycle_reads_settings_per_answer(engine, settings, monkeypatch):
    from sqlalchemy import insert

    from aegisflow.ask_manager.service import ask_cycle

    seen = []
    monkeypatch.setattr(
        Answerer, "__call__", lambda self, claimed, still_mine: seen.append(self.context.timezone)
    )
    root = Path(__file__).resolve().parents[3]
    cycle = ask_cycle(engine, settings, load_registry(root), None, None, root, "worker")
    cycle.answer(MagicMock(), lambda: True)
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="timezone", value="UTC", revision=1, changed_by="owner")
        )
    cycle.answer(MagicMock(), lambda: True)
    assert seen == [settings.timezone, "UTC"]
