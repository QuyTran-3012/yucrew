"""Các ca cô lập dùng chung giữa hai CLI."""

from tests.conformance.isolation.test_behaviour import (
    test_limits,  # noqa: F401
    test_preview_isolated,  # noqa: F401
)
from tests.conformance.isolation.test_binding import test_binding_changed  # noqa: F401
from tests.conformance.isolation.test_containment import (
    test_egress_closed,  # noqa: F401
    test_requests_isolated,  # noqa: F401
    test_snapshot_read_only,  # noqa: F401
)
