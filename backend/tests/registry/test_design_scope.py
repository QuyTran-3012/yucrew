from itertools import product

import pytest

from aegisflow.contracts.artifacts import IntakeFacts
from aegisflow.orchestration.registry import decide_scope


@pytest.mark.parametrize(
    "has_code,choice,data,api,large",
    tuple(product((False, True), ("auto", "always", "skip"), (False, True), (False, True), (False, True))),
)
def test_scope_table(has_code, choice, data, api, large):
    facts = IntakeFacts(changes_data=data, changes_api=api, large=large, reason="reason")
    expected = (
        "full"
        if not has_code
        else "none"
        if choice == "skip"
        else "delta"
        if choice == "always" or data or api or large
        else "none"
    )
    assert decide_scope(facts, choice=choice, has_code=has_code) == expected
