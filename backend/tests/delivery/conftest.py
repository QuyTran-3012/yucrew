"""Fixture dùng chung. Khai báo ở đây, không dùng pytest_plugins: nó va với conftest của tests/api."""

from tests.api.conftest import *  # noqa: F403
from tests.delivery.small_lab import small_lab  # noqa: F401
