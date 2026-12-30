from unittest.mock import MagicMock

from aegisflow.context import agent_statistics
from aegisflow.orchestration import worker
from aegisflow.orchestration.policy import EnginePolicy


def test_statistics_hourly_failure_does_not_stop_fairness(monkeypatch, caplog):
    clock = [100.0]
    calls = []
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), EnginePolicy(subject_version="a" * 64), ""
    )
    for name in ("_beat", "_repositories", "_relay", "_redeliver", "_recover", "_sweep", "_probe"):
        monkeypatch.setattr(service, name, lambda: None)
    monkeypatch.setattr(service, "_fairness", lambda: calls.append("fairness"))

    def refresh(*args):
        calls.append("statistics")
        raise ValueError("private")

    monkeypatch.setattr(agent_statistics, "refresh", refresh)
    service.tick()
    service.tick()
    assert calls == ["statistics", "fairness", "fairness"]
    assert "maintenance statistics ValueError" in caplog.text
    assert "private" not in caplog.text
    clock[0] += 3600
    service.tick()
    assert calls[-2:] == ["statistics", "fairness"]
