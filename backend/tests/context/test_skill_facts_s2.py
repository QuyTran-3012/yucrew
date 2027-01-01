from aegisflow.context.config import Condition
from aegisflow.context.skills import check_condition


def test_fact_condition_distinguishes_true_false_and_unknown():
    condition = Condition(facts_any=("api_change", "data_change"))
    args = (condition, frozenset(), None, frozenset(), frozenset())
    assert check_condition(*args, facts={"api_change": True}) is None
    assert check_condition(*args, facts={"api_change": False, "data_change": False}) == "facts_any"
    assert check_condition(*args, facts={"api_change": False}) == "facts_unknown"
    assert check_condition(*args, facts={}) == "facts_unknown"


def test_empty_fact_condition_does_not_change_serialized_config():
    assert "facts_any" not in Condition().model_dump()
