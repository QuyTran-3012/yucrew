# library-expected: templates/service_test.py::test_service
from sample import ServiceError, approve
import pytest


def test_service() -> None:
    assert approve(2, lambda value: value + 1) == 3
    with pytest.raises(ValueError):
        approve(-1, lambda value: value)
    def fail(value: int) -> int:
        raise OSError("offline")
    with pytest.raises(ServiceError) as error:
        approve(1, fail)
    assert isinstance(error.value.__cause__, OSError)
