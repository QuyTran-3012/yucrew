import pytest
from sqlalchemy import func, select

from aegisflow.db import tables

URL = "/api/v1/bootstrap"
BODY = {
    "template": "next-web",
    "version": "1.0.1",
    "profile": "P1",
    "options": {
        "project_name": "Demo",
        "package_name": "demo",
        "description": "",
        "integrations": [],
        "domains": [],
    },
}


def test_session_csrf_and_preview_no_rows(client, signed_in, engine):
    with engine.connect() as conn:
        before = [
            conn.scalar(select(func.count()).select_from(t))
            for t in (tables.request, tables.event, tables.idempotency_record)
        ]
    assert client.post(URL + "/previews", json=BODY).status_code == 403
    response = client.post(URL + "/previews", json=BODY, headers=signed_in)
    assert response.status_code == 200
    assert response.json()["creation"] == "off"
    with engine.connect() as conn:
        assert before == [
            conn.scalar(select(func.count()).select_from(t))
            for t in (tables.request, tables.event, tables.idempotency_record)
        ]


def test_templates_preview_compare_and_errors(client, signed_in):
    listed = client.get(URL + "/templates")
    assert listed.status_code == 200
    assert [(item["id"], item["version"]) for item in listed.json()] == [("next-web", "1.0.1")]
    old = client.post(URL + "/previews", json=BODY | {"version": "1.0.0"}, headers=signed_in)
    assert old.json()["code"] == "template_withdrawn"
    result = client.post(URL + "/previews/compare", json={"left": BODY, "right": BODY}, headers=signed_in)
    assert result.status_code == 200
    assert result.json()["changed"] == []
    bad = BODY | {"options": BODY["options"] | {"package_name": "../bad"}}
    result = client.post(URL + "/previews", json=bad, headers=signed_in)
    assert result.json()["code"] == "invalid_option"
    assert "../bad" not in result.text


def test_authentication_required(settings, app):
    from fastapi.testclient import TestClient

    with TestClient(app, base_url=settings.console_origin) as anonymous:
        assert anonymous.get(URL + "/templates").status_code == 401
        assert (
            anonymous.post(
                URL + "/previews", json=BODY, headers={"Origin": settings.console_origin}
            ).status_code
            == 401
        )


def test_error_codes_and_no_value_echo(client, signed_in):
    cases = [
        (BODY | {"template": "absent"}, "template_not_found"),
        (BODY | {"profile": "bad"}, "profile_invalid"),
        (BODY | {"profile": "P3"}, "domains_required"),
        (BODY | {"options": BODY["options"] | {"package_name": "../bad"}}, "invalid_option"),
        (BODY | {"options": BODY["options"] | {"package_name": "bad\u0001"}}, "invalid_option"),
        (BODY | {"options": BODY["options"] | {"package_name": 'bad"name'}}, "invalid_option"),
    ]
    for body, code in cases:
        response = client.post(URL + "/previews", json=body, headers=signed_in)
        assert response.json()["code"] == code
        if code == "invalid_option":
            assert response.json()["input"] == "package_name"
            assert body["options"]["package_name"] not in response.text


def test_withdrawn_hidden_and_refused(client, signed_in, app):
    registry = app.state.templates
    template = registry.templates["next-web"]["1.0.1"].model_copy(update={"status": "withdrawn"})
    from aegisflow.bootstrap.contracts import TemplateRegistry

    app.state.templates = TemplateRegistry(templates={"next-web": {"1.0.1": template}})
    assert client.get(URL + "/templates").json() == []
    assert client.post(URL + "/previews", json=BODY, headers=signed_in).json()["code"] == "template_withdrawn"


def test_unavailable_and_capability(client, signed_in, app):
    app.state.settings = app.state.settings.model_copy(update={"bootstrap": "on"})
    assert client.post(URL + "/previews", json=BODY, headers=signed_in).json()["creation"] == "available"
    app.state.templates = None
    assert client.get(URL + "/templates").status_code == 503
    assert (
        client.post(URL + "/previews", json=BODY, headers=signed_in).json()["code"] == "templates_unavailable"
    )
    assert client.get("/healthz").status_code == 200


def test_invalid_nested_options_are_rejected(client, signed_in):
    body = BODY | {"options": BODY["options"] | {"integrations": [{}]}}
    result = client.post(URL + "/previews", json=body, headers=signed_in)
    assert result.status_code == 422
    assert result.json()["code"] == "invalid_option"
    assert result.json()["input"] == "integrations"


def test_broken_directory_at_start(engine, settings, db, monkeypatch, signed_in, client, clock):
    from fastapi.testclient import TestClient

    from aegisflow.api import app as app_module
    from aegisflow.bootstrap.templates import TemplateError

    def broken(root):
        raise TemplateError("missing_templates")

    monkeypatch.setattr(app_module, "load_templates", broken)
    broken_app = app_module.create_app(settings, engine, clock=clock)
    with TestClient(broken_app, base_url=settings.console_origin, cookies=client.cookies) as broken_client:
        assert broken_client.get(URL + "/templates").json()["code"] == "templates_unavailable"
        assert broken_client.get("/healthz").status_code == 200


def test_compare_changed_tree(client, signed_in):
    other = BODY | {"profile": "P2", "options": BODY["options"] | {"integrations": ["mail"]}}
    response = client.post(URL + "/previews/compare", json={"left": BODY, "right": other}, headers=signed_in)
    assert "src/adapters/mail/adapter.ts" in response.json()["added"]


@pytest.mark.parametrize(
    "profile,sent", [("P1", {}), ("P2", {"integrations": ["mail"]}), ("P3", {"domains": ["billing"]})]
)
def test_an_unsent_list_option_is_an_empty_list(client, signed_in, profile, sent):
    """Trang chỉ gửi danh sách mà profile dùng tới: thiếu hay rỗng phải ra cùng một cây và digest."""
    scalars = {name: BODY["options"][name] for name in ("project_name", "package_name", "description")}
    shown = client.post(
        URL + "/previews", json=BODY | {"profile": profile, "options": scalars | sent}, headers=signed_in
    )
    full = client.post(
        URL + "/previews",
        json=BODY | {"profile": profile, "options": BODY["options"] | sent},
        headers=signed_in,
    )
    assert shown.status_code == full.status_code == 200, shown.text
    assert shown.json()["digest"] == full.json()["digest"]
    assert shown.json()["files"] == full.json()["files"]
    missing = scalars | sent
    del missing["package_name"]
    refused = client.post(
        URL + "/previews", json=BODY | {"profile": profile, "options": missing}, headers=signed_in
    )
    assert refused.json()["code"] == "invalid_option"
