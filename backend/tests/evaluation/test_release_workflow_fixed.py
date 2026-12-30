"""Loại workflow được chốt lúc tạo: không route nào đổi được nó, kể cả trước khi dispatch."""

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from tests.api.test_requests import create
from tests.api.test_requests import project as project

CREATE = "/api/v1/projects/{project_id}/requests"


def _writes(document):
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            if method in ("post", "put", "patch", "delete"):
                yield path, method, operation


def _properties(document, node, seen=frozenset()):
    """Tên mọi field nằm trong một schema, đi qua $ref."""
    names = set()
    if isinstance(node, dict):
        ref = node.get("$ref")
        if ref and ref not in seen:
            target = document["components"]["schemas"][ref.rsplit("/", 1)[1]]
            names |= _properties(document, target, seen | {ref})
        names |= set(node.get("properties", {}))
        for value in node.values():
            names |= _properties(document, value, seen)
    elif isinstance(node, list):
        for value in node:
            names |= _properties(document, value, seen)
    return names


def test_only_creation_accepts_a_workflow(app):
    document = app.openapi()
    accepting = {
        path
        for path, _, operation in _writes(document)
        if "workflow" in _properties(document, operation.get("requestBody", {}))
    }
    assert accepting == {CREATE}


@pytest.mark.parametrize("draft", [False, True])
def test_sending_another_workflow_never_changes_the_request(client, app, db, signed_in, project, draft):
    assert create(client, signed_in, project, draft=draft).status_code == 201
    row = db.execute(select(t.request)).one()
    tried = 0
    for path, method, _ in _writes(app.openapi()):
        if "{request_id}" not in path:
            continue
        url = path.replace("{project_id}", project).replace("{request_id}", row.id)
        db.rollback()
        revision = db.scalar(select(t.request.c.revision))
        client.request(
            method,
            url,
            json={"workflow": "bugfix"},
            headers=signed_in | {"Idempotency-Key": f"switch-{tried}", "If-Match": f'"{revision}"'},
        )
        tried += 1
        db.rollback()
        assert db.scalars(select(t.request.c.workflow)).all() == ["feature"], path
    assert tried >= 3
