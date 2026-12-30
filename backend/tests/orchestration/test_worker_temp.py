import tempfile
from pathlib import Path

from aegisflow.orchestration import worker
from tests.orchestration.test_worker_accounts import capture


def test_main_sets_temporary_root_before_any_adapter(monkeypatch, tmp_path):
    original = worker.FakeAdapter

    def adapter(registry):
        assert Path(tempfile.gettempdir()) == tmp_path / "tmp"
        return original(registry)

    monkeypatch.setattr(worker, "FakeAdapter", adapter)
    capture(monkeypatch, tmp_path, {"EXECUTION": "simulated"})
