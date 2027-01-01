from pathlib import Path

import yaml


def test_install_provisions_diagrams_without_api_docker():
    root = Path(__file__).resolve().parents[3]
    compose = yaml.safe_load((root / "deploy/compose.home.yaml").read_text())
    for service in ("api", "worker"):
        assert (
            compose["services"][service]["environment"]["YUCREW_DIAGRAM_IMAGE"]
            == "${YUCREW_DIAGRAM_IMAGE:-unavailable}"
        )
    api = compose["services"]["api"]
    assert not any("docker.sock" in volume for volume in api["volumes"])
    assert api["cap_drop"] == ["ALL"]
    assert api["security_opt"] == ["no-new-privileges:true"]
    assert api["read_only"] is True
    assert any(volume.endswith("/data:ro") for volume in api["volumes"])
    script = (root / "yucrew").read_text()
    build = script.split("build() {", 1)[1].split("compose_supported()", 1)[0]
    assert "deploy/runtime/diagram.Dockerfile" in build
    assert "export YUCREW_DIAGRAM_IMAGE=$label" in build
    assert "old_diagram=${YUCREW_DIAGRAM_IMAGE:-unavailable}" in build
    variables = script.split("write_vars() {", 1)[1].split("\n}", 1)[0]
    assert "YUCREW_DIAGRAM_IMAGE=%s" in variables
    update = script.split("update() {", 1)[1].split("\n}", 1)[0]
    assert "^YUCREW_DIAGRAM_IMAGE=.*" in update


def test_worker_starts_independent_diagram_cycle_and_stops(tmp_path, monkeypatch):
    from threading import Event, current_thread
    from unittest.mock import MagicMock

    from aegisflow.orchestration import worker
    from aegisflow.settings import Settings

    entered, stopped = Event(), Event()
    settings = Settings(database_url="unused", data_dir=tmp_path, diagram_image="local:test")
    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        data_dir=tmp_path,
        settings=settings,
    )
    assert service.diagram_cycle is not None and service.diagram_cycle.image == "local:test"
    service.graph_cycle = None
    service.skill_search_cycle = MagicMock()
    service.skill_search_cycle.run.return_value = False
    ticks, calls = [], []
    monkeypatch.setattr(worker.signal, "signal", lambda *a: None)
    monkeypatch.setattr(service, "tick", lambda: ticks.append(current_thread().name) or 0)

    def cycle(stop):
        calls.append(current_thread().name)
        entered.set()
        while not stop():
            stopped.wait(0.005)
        stopped.set()
        return False

    monkeypatch.setattr(service.diagram_cycle, "run", cycle)

    def work(coroutine):
        coroutine.close()
        assert entered.wait(4)
        assert ticks and calls[-1] not in ticks

    monkeypatch.setattr(worker.asyncio, "run", work)
    service.run(False)
    assert stopped.is_set()
