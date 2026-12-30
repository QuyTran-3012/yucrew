from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from aegisflow.runtime import account_check as check
from aegisflow.runtime import accounts as a
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.conftest import *  # noqa: F403
from tests.runtime.test_accounts import intend, passed


@pytest.mark.parametrize("answered", [(), ("one", "three"), ("one", "two", "three")])
def test_custom_models_save_exactly_answers(engine, db, tmp_path, monkeypatch, answered):
    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    seen = []

    def request(_egress, method, _path, payload=None):
        if method == "GET":
            return 404, None
        assert payload is not None
        model = payload["model"]
        seen.append(model)
        if model not in answered:
            return 404, {"error": {"code": "model_not_found"}}
        return 200, {"model": model, "object": "response", "output": []}

    monkeypatch.setattr(check, "_request", request)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        form = a.AccountForm(
            provider="openai",
            kind="api_key",
            label="Local",
            custom_origin="https://provider.test",
            api_path="/v1",
            models=("one", "two", "three"),
        )
        draft = a.create_draft(conn, owner, form, "fake-" + uuid4().hex)
    assert check.run_check(engine, box, draft["id"], "worker")
    assert seen == ["one", "two", "three"]
    with engine.begin() as conn:
        result = a.read_draft(conn, owner, draft["id"])
        assert result["result_code"] == ("ok" if answered else "model_missing")
        if not answered:
            with pytest.raises(a.AccountError):
                a.save_draft(conn, owner, draft["id"], result["revision"], result["fingerprint"])
            return
        intent = a.save_draft(conn, owner, draft["id"], result["revision"], result["fingerprint"])
    a.process_save(engine, tmp_path, box, intent)
    with engine.connect() as conn:
        allowed = set(
            conn.scalars(select(t.runtime_account_model.c.model).where(t.runtime_account_model.c.allowed))
        )
        assert allowed == set(answered)


def test_replacing_key_keeps_allowed_set(engine, db, tmp_path, monkeypatch):
    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    item = passed(engine, box, owner)
    intent = intend(engine, owner, item)
    a.process_save(engine, tmp_path, box, intent)
    with engine.begin() as conn:
        account = conn.execute(select(t.runtime_account)).mappings().one()
        identity = account["id"]
        conn.execute(
            update(t.runtime_account_model)
            .where(t.runtime_account_model.c.model == "large")
            .values(allowed=False)
        )
        conn.execute(
            insert(t.automatic_model).values(
                cli="claude", tier="strong", model="large", revision=1, changed_by=owner
            )
        )
        form = a.AccountForm(provider="anthropic", kind="api_key", label="Test", models=("unwanted",))
        item = a.create_draft(conn, owner, form, "fake-" + uuid4().hex, account_id=identity)
    seen = []

    def request(_egress, method, _path, payload=None):
        if method == "GET":
            return 200, {"data": [{"id": "unwanted"}]}
        assert payload is not None
        seen.append(payload["model"])
        return 200, {"model": payload["model"], "type": "message", "content": []}

    monkeypatch.setattr(check, "_request", request)
    assert check.run_check(engine, box, item["id"], "worker")
    with engine.connect() as conn:
        item = a.read_draft(conn, owner, item["id"])
    intent = intend(engine, owner, item)
    a.process_save(engine, tmp_path, box, intent)
    assert seen == ["small"]
    with engine.connect() as conn:
        rows = {r.model: r.allowed for r in conn.execute(select(t.runtime_account_model))}
        assert rows == {"small": True, "large": False, "unwanted": False}


def test_account_form_has_only_models():
    assert "cheap_model" not in a.AccountForm.model_fields
    with pytest.raises(a.AccountError, match="form_invalid"):
        a.AccountForm(
            provider="openai", kind="api_key", label="Test", models=tuple(str(i) for i in range(6))
        ).normalized()


def test_no_answers_reports_first_model_reason(monkeypatch):
    from aegisflow.runtime.provider_egress_wire import Limits

    seen = []

    def request(_egress, method, _path, payload=None):
        if method == "GET":
            return 404, None
        assert payload is not None
        seen.append(payload["model"])
        return (404, None) if payload["model"] == "first" else (401, None)

    monkeypatch.setattr(check, "_request", request)
    form = a.AccountForm(
        provider="openai",
        kind="api_key",
        label="Test",
        custom_origin="https://provider.test",
        api_path="/v1",
        models=("first", "second"),
    )
    with pytest.raises(check.CheckFailure, match="model_missing"):
        check._check(
            form.normalized(),
            "fake-" + uuid4().hex,
            {"lines": [], "models": []},
            trust=None,
            limits=Limits(),
            resolver=None,
        )
    assert seen == ["first", "second"]


def test_empty_models_use_database_automatic_before_installed_defaults(engine, db, tmp_path, monkeypatch):
    owner = uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        conn.execute(
            insert(t.automatic_model),
            [
                dict(cli="codex", tier=tier, model=model, revision=1, changed_by=owner)
                for tier, model in [("cheap", "first"), ("strong", "second")]
            ],
        )
        form = a.AccountForm(
            provider="openai",
            kind="api_key",
            label="Test",
            custom_origin="https://provider.test",
            api_path="/v1",
        )
        item = a.create_draft(conn, owner, form, "fake-" + uuid4().hex)
    seen = []

    def request(_egress, method, _path, payload=None):
        if method == "GET":
            return 404, None
        assert payload is not None
        seen.append(payload["model"])
        return 200, {"model": payload["model"], "object": "response", "output": []}

    monkeypatch.setattr(check, "_request", request)
    assert check.run_check(
        engine, box, item["id"], "worker", model_defaults=(("codex", "cheap", "installed"),)
    )
    assert seen == ["first", "second"]
    with engine.connect() as conn:
        assert a.read_draft(conn, owner, item["id"])["result_code"] == "ok"


@pytest.mark.parametrize("last_answers", [False, True])
def test_model_timeout_keeps_first_reason_and_other_answers(monkeypatch, last_answers):
    from aegisflow.runtime.provider_egress import EgressError
    from aegisflow.runtime.provider_egress_wire import Limits

    seen = []

    def request(_egress, method, _path, payload=None):
        if method == "GET":
            return 404, None
        assert payload is not None
        model = payload["model"]
        seen.append(model)
        if model == "second":
            raise EgressError("timeout")
        if model == "third" and last_answers:
            return 200, {"model": model, "object": "response", "output": []}
        return 404, None

    monkeypatch.setattr(check, "_request", request)
    form = a.AccountForm(
        provider="openai",
        kind="api_key",
        label="Test",
        custom_origin="https://provider.test",
        api_path="/v1",
        models=("first", "second", "third"),
    )
    result = {"lines": [], "models": []}

    def run():
        check._check(
            form.normalized(),
            "fake-" + uuid4().hex,
            result,
            trust=None,
            limits=Limits(),
            resolver=None,
        )

    if last_answers:
        run()
    else:
        with pytest.raises(check.CheckFailure, match="model_missing"):
            run()
    assert seen == ["first", "second", "third"]
    assert [item["model"] for item in result["models"] if item["status"] == "available"] == (
        ["third"] if last_answers else []
    )
