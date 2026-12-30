"""Danh sách gói cần thêm vào Library và lệnh đặt sang bên."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403

URL = "/api/v1/library/outside"


@pytest.fixture
def planned(engine, owner, seed_gate):
    """Request có plan khai gói, mặc định đã được duyệt."""

    def make(project, name, *, ecosystem="npm", purpose="Dates", decision="approved", active=True, day=1):
        gate = seed_gate(project)
        entry = {"name": name, "ecosystem": ecosystem, "purpose": purpose, "reason": "Nothing fits"}
        with engine.begin() as conn:
            conn.execute(
                update(t.plan)
                .where(t.plan.c.request_id == gate.request_id)
                .values(payload={"tasks": [], "outside_library": [entry]})
            )
            opened = conn.execute(select(t.gate).where(t.gate.c.request_id == gate.request_id)).one()
            conn.execute(
                insert(t.approval).values(
                    project_id=project,
                    id=gate.request_id + "-approval",
                    request_id=gate.request_id,
                    gate_run_id=opened.gate_run_id,
                    gate="plan",
                    target_id="plan",
                    revision=1,
                    digest=opened.digest,
                    decision=decision,
                    actor_id=owner,
                    decided_at=datetime(2026, 12, day, tzinfo=UTC),
                    active=active,
                )
            )
        return gate.request_id

    return make


def _post(client, signed_in, action, package, key, **over):
    body = {"ecosystem": package["ecosystem"], "name": package["name"], "revision": package["revision"]}
    return client.post(
        f"{URL}/{action}",
        headers=signed_in | {"Idempotency-Key": key, "If-Match": package["etag"]},
        json=body | over,
    )


def test_same_package_in_two_projects_is_one_row(client, signed_in, member_project, planned):
    first, second = member_project("Atlas"), member_project("Beacon")
    planned(first, "Date-FNS", purpose="Old", day=1)
    newest = planned(second, "date-fns", purpose="New", day=5)
    view = client.get(URL).json()
    assert (view["open"], view["canChange"]) == (1, True)
    (row,) = view["packages"]
    assert (row["name"], row["state"], row["purpose"], row["usesTotal"]) == ("date-fns", "open", "New", 2)
    assert row["firstAt"].startswith("2026-12-01")
    assert row["uses"][0]["requestId"] == newest
    assert [p["projectName"] for p in row["projects"]] == ["Atlas", "Beacon"]


def test_only_plans_with_a_valid_approval_count(client, signed_in, member_project, planned):
    project = member_project("Atlas")
    planned(project, "rejected-one", decision="rejected")
    planned(project, "revoked-one", active=False)
    assert client.get(URL).json() == {"packages": [], "open": 0, "canChange": True}


def test_other_projects_stay_hidden(client, signed_in, member_project, make_project, planned):
    planned(make_project("Hidden"), "secret-package")
    planned(member_project("Atlas"), "date-fns")
    response = client.get(URL)
    assert [p["name"] for p in response.json()["packages"]] == ["date-fns"]
    assert "Hidden" not in response.text


def test_set_aside_and_bring_back(client, signed_in, member_project, planned, engine):
    planned(member_project("Atlas"), "date-fns")
    (row,) = client.get(URL).json()["packages"]
    first = _post(client, signed_in, "set-aside", row, "one", reason=" Intl is enough ")
    assert first.json() == {"kind": "recorded", "value": {"revision": 1}}
    assert _post(client, signed_in, "set-aside", row, "one", reason=" Intl is enough ").json() == first.json()
    assert _post(client, signed_in, "set-aside", row, "one", reason="Other").status_code == 409
    assert _post(client, signed_in, "set-aside", row, "two", reason="Late").status_code == 412
    view = client.get(URL).json()
    (row,) = view["packages"]
    assert (view["open"], row["state"], row["reason"], row["revision"]) == (
        0,
        "set_aside",
        "Intl is enough",
        1,
    )
    assert _post(client, signed_in, "set-aside", row, "three", reason="Again").status_code == 409
    assert _post(client, signed_in, "bring-back", row, "four").json()["value"] == {"revision": 2}
    view = client.get(URL).json()
    assert (view["open"], view["packages"][0]["reason"]) == (1, None)
    with engine.connect() as conn:
        details = conn.scalars(
            select(t.audit_log.c.detail)
            .where(t.audit_log.c.action == "library.command")
            .order_by(t.audit_log.c.id)
        ).all()
    assert [(d["resource"], d["reason"]) for d in details] == [
        ("set-aside:outside:npm:date-fns", "Intl is enough"),
        ("bring-back:outside:npm:date-fns", None),
    ]


def test_commands_refuse_unknown_packages_and_bad_reasons(client, signed_in, member_project, planned):
    planned(member_project("Atlas"), "date-fns")
    (row,) = client.get(URL).json()["packages"]
    assert _post(client, signed_in, "set-aside", row | {"name": "other"}, "a", reason="No").status_code == 404
    assert _post(client, signed_in, "set-aside", row | {"name": "../x"}, "b", reason="No").status_code == 404
    assert _post(client, signed_in, "set-aside", row, "c", reason="   ").status_code == 422
    assert _post(client, signed_in, "set-aside", row, "d", reason="x" * 301).status_code == 422
    secret = "ghp_" + "a1B2" * 9
    refused = _post(client, signed_in, "set-aside", row, "e", reason=secret)
    assert refused.status_code == 422 and secret not in refused.text
    no_tag = client.post(
        f"{URL}/set-aside",
        headers=signed_in | {"Idempotency-Key": "f"},
        json={"ecosystem": "npm", "name": "date-fns", "revision": 0, "reason": "No"},
    )
    assert no_tag.status_code == 428


def test_member_who_is_not_the_owner_only_reads(client, signed_in, member_project, planned, engine, owner):
    planned(member_project("Atlas"), "date-fns")
    with engine.begin() as conn:
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    view = client.get(URL).json()
    assert view["canChange"] is False and len(view["packages"]) == 1
    assert _post(client, signed_in, "set-aside", view["packages"][0], "a", reason="No").status_code == 404


def _scan(engine, project, repo, names, *, bound=True):
    with engine.begin() as conn:
        found = conn.execute(select(t.repository_binding).where(t.repository_binding.c.id == repo)).one()
        actor = conn.scalar(select(t.actor.c.id).limit(1))
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project,
                repository_id=repo,
                repository_epoch=found.epoch,
                base_sha=found.remote_sha,
                library_digest="a" * 64,
                proposal={
                    "entries": [],
                    "omitted": 0,
                    "packages": [{"ecosystem": "npm", "name": name} for name in names],
                },
            )
        )
        if bound:
            conn.execute(
                insert(t.project_library_binding).values(
                    project_id=project,
                    revision=1,
                    scopes=[],
                    confirmed_by=actor,
                    confirmed_at=datetime(2026, 12, 1, tzinfo=UTC),
                )
            )


def test_packages_already_in_a_project(client, signed_in, member_project, planned, bind_repository, engine):
    project, loose = member_project("Atlas"), member_project("Loose")
    planned(project, "date-fns")
    _scan(engine, project, bind_repository(project, remote_sha="a" * 40), ["date-fns", "nanoid"])
    _scan(engine, loose, bind_repository(loose, remote_sha="b" * 40), ["not-confirmed"], bound=False)
    view = client.get(URL).json()
    assert {p["name"]: p["state"] for p in view["packages"]} == {"date-fns": "open", "nanoid": "existing"}
    assert view["open"] == 1
    existing = next(p for p in view["packages"] if p["name"] == "nanoid")
    assert _post(client, signed_in, "set-aside", existing, "a", reason="No").status_code == 404
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == project)
            .values(remote_sha="c" * 40)
        )
    assert [p["name"] for p in client.get(URL).json()["packages"]] == ["date-fns"]


def test_a_package_leaves_once_the_library_knows_it(
    client, signed_in, member_project, planned, app, settings, engine, owner
):
    from pathlib import Path

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.library import lifecycle, loader

    project = member_project("Atlas")
    planned(project, "react")
    planned(project, "date-fns")
    assert len(client.get(URL).json()["packages"]) == 2
    root = Path(__file__).resolve().parents[3]
    release = loader.read_library(root / "library")
    bundle = agent_versions.with_library(
        agent_versions.installed_bundle(root, settings),
        release.files,
        LibraryPolicy(library_digest=release.digest, stages=()),
    )
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        lifecycle.import_release(conn, lifecycle.prepare(root / "library"), owner)
    app.state.agent_bundle = bundle
    assert [p["name"] for p in client.get(URL).json()["packages"]] == ["date-fns"]


def test_migration_goes_down_and_up(engine, db):
    from alembic import command
    from sqlalchemy import func

    from aegisflow.db.migrate import alembic_config, migrate

    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0027_base_refresh")
        assert conn.scalar(select(func.to_regclass("outside_package"))) is None
        migrate(conn)
        assert conn.scalar(select(func.count()).select_from(t.outside_package)) == 0
