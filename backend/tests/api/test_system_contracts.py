import pytest
from pydantic import ValidationError

from aegisflow.api.system_contracts import SystemCleanupRequest, SystemCommandReceipt, SystemService
from aegisflow.ops.services import SERVICES


def test_contract_aliases_and_frozen():
    receipt = SystemCommandReceipt(command_id="c")
    assert receipt.model_dump(by_alias=True) == {"commandId": "c"}
    with pytest.raises(ValidationError):
        receipt.command_id = "other"
    with pytest.raises(ValidationError):
        SystemCleanupRequest.model_validate({"digest": "x", "ids": ("a",), "extra": True})


def test_service_ids_and_missing_data():
    assert SERVICES == ("database", "api", "web", "proxy", "worker", "timer", "preview")
    service = SystemService(
        id="worker",
        state="missing",
        since=None,
        restarts=None,
        image=None,
        version=None,
        cpu_percent=None,
        memory_bytes=None,
        last_exit=None,
        actions=(),
        pending=None,
    )
    assert service.model_dump(by_alias=True)["memoryBytes"] is None
