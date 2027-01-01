from datetime import UTC, datetime

from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.schedule import schedule_next
from aegisflow.settings import Settings
from tests.orchestration.conftest import REGISTRY


def test_worker_snapshots_settings_for_each_stage(
    client, signed_in, settings, engine, make_project, make_request, tmp_path, app
):
    seen = []
    settings = settings.model_copy(update={"preview_install_id": "test-install"})
    app.state.settings = settings

    class Adapter(FakeAdapter):
        current: Settings

        def with_settings(self, current):
            result = Adapter(REGISTRY)
            result.current = current
            return result

        def run(self, stage_input, output_dir, stop):
            seen.append(
                (
                    self.current.dependencies,
                    self.current.previews,
                    self.current.code_map_prompt,
                    self.current.code_map_prompt_tokens,
                )
            )
            if len(seen) == 1:
                etag = client.get("/api/v1/settings/dependencies").headers["etag"]
                changed = client.post(
                    "/api/v1/settings/dependencies",
                    json={"value": "off", "revision": 1},
                    headers=signed_in | {"Idempotency-Key": "during-stage", "If-Match": etag},
                )
                assert changed.status_code == 200
                assert self.current.dependencies == "on"
                assert client.get("/api/v1/settings").json()["dependencies"] is False
                preview = "/api/v1/settings/previews"
                changed = client.post(
                    preview,
                    json={"value": "off", "revision": 0},
                    headers=signed_in
                    | {"Idempotency-Key": "preview-during", "If-Match": client.get(preview).headers["etag"]},
                )
                assert changed.status_code == 200
                assert client.get("/api/v1/settings").json()["previews"] is False
                assert self.current.previews == "on"
                url = "/api/v1/settings/code_map_prompt"
                assert (
                    client.post(
                        url,
                        json={"value": "off", "revision": 1},
                        headers=signed_in
                        | {"Idempotency-Key": "map-during", "If-Match": client.get(url).headers["etag"]},
                    ).status_code
                    == 200
                )
                assert self.current.code_map_prompt == "on"
                assert self.current.code_map_prompt_tokens == 300
            return super().run(stage_input, output_dir, stop)

    switch = "/api/v1/settings/dependencies"
    etag = client.get(switch).headers["etag"]
    assert (
        client.post(
            switch,
            json={"value": "on", "revision": 0},
            headers=signed_in | {"Idempotency-Key": "worker-setting", "If-Match": etag},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/settings").json()["dependencies"] is True
    assert client.get("/api/v1/settings").json()["previews"] is True
    for key, value in (("code_map_prompt", "on"), ("code_map_prompt_tokens", 300)):
        url = f"/api/v1/settings/{key}"
        assert (
            client.post(
                url,
                json={"value": value, "revision": 0},
                headers=signed_in
                | {"Idempotency-Key": f"worker-{key}", "If-Match": client.get(url).headers["etag"]},
            ).status_code
            == 200
        )
    project = make_project("dynamic-worker")
    request_id = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (run,) = schedule_next(conn, request, registry=REGISTRY, now=datetime.now(UTC))
    assert (
        run_stage(
            engine,
            BlobStore(tmp_path),
            Adapter(REGISTRY),
            REGISTRY,
            EnginePolicy(),
            project,
            run,
            "worker",
            settings=settings,
        )
        == "accepted"
    )
    assert client.get(switch).json()["value"] == "off"
    second = make_request(project, base_sha="b" * 40)
    with engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == second).with_for_update()).one()
        (run,) = schedule_next(conn, request, registry=REGISTRY, now=datetime.now(UTC))
    assert (
        run_stage(
            engine,
            BlobStore(tmp_path),
            Adapter(REGISTRY),
            REGISTRY,
            EnginePolicy(),
            project,
            run,
            "worker",
            settings=settings,
        )
        == "accepted"
    )
    assert seen == [("on", "on", "on", 300), ("off", "off", "off", 300)]


def test_worker_maintenance_reads_current_timezone(client, signed_in, settings, engine, monkeypatch):
    from unittest.mock import MagicMock

    from aegisflow.ask_manager import schedule
    from aegisflow.orchestration.worker import WorkerService

    seen = []
    monkeypatch.setattr(schedule, "run_due", lambda engine, now, zone: seen.append(zone) or 0)
    service = WorkerService(engine, MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", settings=settings)
    for name in (
        "_beat",
        "_repositories",
        "_relay",
        "_redeliver",
        "_recover",
        "_sweep",
        "_fairness",
        "_probe",
        "_library",
        "_scan_library",
    ):
        monkeypatch.setattr(service, name, lambda: 0)
    service._next_statistics = service._next_library = service._next_scan = float("inf")
    service.tick()
    url = "/api/v1/settings/timezone"
    assert (
        client.post(
            url,
            json={"value": "UTC", "revision": 0},
            headers=signed_in
            | {"Idempotency-Key": "worker-zone", "If-Match": client.get(url).headers["etag"]},
        ).status_code
        == 200
    )
    service.tick()
    assert seen == [settings.timezone, "UTC"]


def test_real_adapter_uses_immutable_switches_for_install(settings):
    from types import SimpleNamespace
    from typing import Any, cast
    from unittest.mock import MagicMock

    from aegisflow.execution.routed_adapter import RoutedAdapter
    from aegisflow.execution.stage_runtime import dependencies_installer

    system = SimpleNamespace(settings=settings)
    adapter = RoutedAdapter(
        MagicMock(),
        settings,
        REGISTRY,
        MagicMock(),
        store=MagicMock(),
        fake=MagicMock(),
        build=MagicMock(),
        certified=frozenset(),
        system_stages=cast(Any, system),
    )
    first = adapter.with_settings(settings.model_copy(update={"dependencies": "on", "previews": "on"}))
    second = adapter.with_settings(settings.model_copy(update={"dependencies": "off", "previews": "off"}))
    assert first.system_stages is not None and second.system_stages is not None
    assert adapter.system_stages is not None
    calls = []

    def install(*args, **kwargs):
        calls.append(kwargs["enabled"])

    dependencies_installer(first.system_stages.settings, "request", installer=install)(
        None, None, deadline_s=1
    )
    dependencies_installer(second.system_stages.settings, "request", installer=install)(
        None, None, deadline_s=1
    )
    assert calls == [True, False]
    assert first.settings.previews == "on" and second.settings.previews == "off"
    assert adapter.system_stages.settings is settings


def test_certified_knowledge_survives_environment_changes(engine, settings):
    from unittest.mock import MagicMock

    from sqlalchemy import insert

    from aegisflow.effective_settings import effective
    from aegisflow.execution.routed_adapter import RoutedAdapter

    certified = settings.model_copy(update={"knowledge": "on"})
    adapter = RoutedAdapter(
        engine,
        certified,
        REGISTRY,
        MagicMock(),
        store=MagicMock(),
        fake=MagicMock(),
        build=MagicMock(),
        certified=frozenset(),
    )
    with engine.begin() as conn:
        assert adapter.with_settings(effective(conn, settings)).settings.knowledge == "on"
        conn.execute(
            insert(t.safe_setting).values(key="knowledge", value="off", revision=1, changed_by="owner")
        )
        assert adapter.with_settings(effective(conn, certified)).settings.knowledge == "off"
