"""Kiểm tra đủ mọi ca Codex được đăng ký."""

import inspect

from aegisflow.runtime.conformance import CODEX_CASES
from tests.conformance.codex import test_codex, test_shared


def test_codex_package_has_exactly_one_test_per_case():
    names = []
    for module in (test_codex, test_shared):
        for value in vars(module).values():
            if not inspect.isfunction(value) or not value.__name__.startswith("test_"):
                continue
            for marker in getattr(value, "pytestmark", ()):
                if marker.name == "case":
                    names.append(marker.args[0])
    assert sorted(names) == sorted(CODEX_CASES)
