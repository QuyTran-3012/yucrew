from aegisflow.runtime.account_models import models_to_check


def test_selected_models_are_unique_and_limited():
    form = {"provider": "anthropic", "models": ("one", "two", "one")}
    assert models_to_check(form, (), ()) == ("one", "two")


def test_recheck_only_allowed_models_automatic_first():
    form = {"provider": "openai", "models": ()}
    defaults = (("codex", "cheap", "auto"), ("codex", "strong", "off"))
    known = tuple((f"model-{i}", True) for i in range(8)) + (("auto", True), ("off", False))
    assert models_to_check(form, defaults, known) == ("auto", "model-0", "model-1", "model-2", "model-3")


def test_model_allowance_defaults_to_false_in_schema():
    from aegisflow.db import tables

    column = tables.runtime_account_model.c.allowed
    assert not column.nullable
    from sqlalchemy import DefaultClause

    assert isinstance(column.server_default, DefaultClause)
    assert str(column.server_default.arg) == "false"
