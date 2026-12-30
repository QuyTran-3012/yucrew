import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.decisions import DecisionBody, decide
from aegisflow.api.design_threads import OpenDesignThreadBody, open_thread
from aegisflow.api.sessions import Actor
from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from tests.api.conftest import artifact_row


@pytest.fixture
def project(member_project, bind_repository):
    project_id = member_project("design-threads")
    bind_repository(project_id)
    return project_id


def _add_design(engine, seeded, *, digest="d" * 64, component="OldCard", path="src/card.tsx"):
    rows = []
    contents = (
        (
            "prototype",
            {
                "mode": "static_html",
                "preview_urls": (),
                "states": (),
                "components": {"reused": (), "created": ({"name": component, "path": path},)},
                "preview_only_files": (),
                "changes": (),
                "patch_sha256": "a" * 64,
                "snapshot_id": "snapshot",
            },
        ),
        ("tokens", {"used": {"color.brand": "#fff"}, "proposed": (), "digest": "b" * 64}),
        (
            "design_check",
            {
                "hardcoded_values": (),
                "axe": (),
                "console_errors": (),
                "screenshots": (
                    {"comparison_key": "settings-success", "path": "shots/a.png", "sha256": "c" * 64},
                ),
                "passed": True,
            },
        ),
    )
    with engine.begin() as conn:
        for kind, content in contents:
            run_id, attempt_id = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute(
                insert(tables.stage_run).values(
                    project_id=seeded.project_id,
                    id=run_id,
                    request_id=seeded.request_id,
                    stage_id=f"source_{kind}",
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(tables.attempt).values(
                    project_id=seeded.project_id,
                    id=attempt_id,
                    request_id=seeded.request_id,
                    stage_run_id=run_id,
                    generation=1,
                    policy_epoch=1,
                )
            )
            row = artifact_row(
                seeded.project_id,
                seeded.request_id,
                run_id,
                attempt_id,
                kind,
                content=content,
                sha256=digest if kind == "design_check" else uuid.uuid4().hex * 2,
            )
            conn.execute(insert(tables.artifact).values(row))
            rows.append(row)
    return digest


def _headers(signed_in, key):
    return signed_in | {"Idempotency-Key": key}


def _url(seeded):
    return f"/api/v1/projects/{seeded.project_id}/requests/{seeded.request_id}/design-threads"


def test_open_list_close_and_block_design_approval(client, db, engine, signed_in, project, seed_gate):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)
    with engine.begin() as conn:
        conn.execute(
            update(tables.gate)
            .where(tables.gate.c.project_id == project, tables.gate.c.gate_run_id == seeded.gate_run_id)
            .values(digest=digest)
        )
    secret = "gh" + "s_" + "x" * 36
    created = client.post(
        _url(seeded),
        json={"targetKind": "component", "targetId": "OldCard", "body": secret, "digest": digest},
        headers=_headers(signed_in, "open-thread"),
    )
    assert created.status_code == 200
    thread_id = created.json()["value"]["threadId"]
    listed = client.get(_url(seeded))
    assert listed.status_code == 200
    assert listed.json()[0]["place"] == {
        "threadId": thread_id,
        "state": "same",
        "targetId": "OldCard",
        "candidates": [],
    }
    blocked = client.post(
        f"/api/v1/projects/{project}/requests/{seeded.request_id}/approvals",
        json={
            "gateRunId": seeded.gate_run_id,
            "gate": "design",
            "revision": 1,
            "digest": digest,
            "decision": "approve",
        },
        headers=_headers(signed_in, "approve-thread") | {"If-Match": etag_of(seeded.gate_run_id, 1)},
    )
    assert (blocked.status_code, blocked.json()["reasons"]) == (422, ["design_threads_open"])
    closed = client.post(
        f"{_url(seeded)}/{thread_id}/close",
        json={"revision": 1, "reason": "Resolved in the next version"},
        headers=_headers(signed_in, "close-thread") | {"If-Match": etag_of(thread_id, 1)},
    )
    assert closed.status_code == 200
    assert (
        client.post(
            f"{_url(seeded)}/{thread_id}/close",
            json={"revision": 1, "reason": "Resolved in the next version"},
            headers=_headers(signed_in, "stale-close") | {"If-Match": etag_of(thread_id, 1)},
        ).status_code
        == 412
    )
    db.rollback()
    payloads = db.scalars(select(tables.event.c.payload)).all()
    payloads += db.scalars(select(tables.outbox.c.payload)).all()
    assert all(secret not in str(payload) for payload in payloads)


def test_open_rejects_stale_digest_and_unknown_target_without_echoing_it(
    client, engine, signed_in, project, seed_gate
):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)
    stale = client.post(
        _url(seeded),
        json={"targetKind": "component", "targetId": "OldCard", "body": "comment", "digest": "e" * 64},
        headers=_headers(signed_in, "stale-thread"),
    )
    assert stale.status_code == 412
    unknown = client.post(
        _url(seeded),
        json={"targetKind": "component", "targetId": "NotPresent", "body": "comment", "digest": digest},
        headers=_headers(signed_in, "bad-target"),
    )
    assert (unknown.status_code, unknown.json()["code"]) == (422, "blocked")
    assert "NotPresent" not in unknown.text


def test_comment_follows_a_renamed_component_even_when_the_old_runs_were_replaced(
    client, engine, signed_in, project, seed_gate
):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)
    for number, target in enumerate((("component", "OldCard"), ("token", "color.brand"))):
        assert (
            client.post(
                _url(seeded),
                json={"targetKind": target[0], "targetId": target[1], "body": "comment", "digest": digest},
                headers=_headers(signed_in, f"open-{number}"),
            ).status_code
            == 200
        )
    with engine.begin() as conn:
        conn.execute(
            update(tables.stage_run)
            .where(tables.stage_run.c.stage_id.like("source_%"))
            .values(reason="superseded")
        )
    _add_design(engine, seeded, digest="e" * 64, component="NewCard")
    places = {item["targetId"]: item["place"] for item in client.get(_url(seeded)).json()}
    assert (places["OldCard"]["state"], places["OldCard"]["targetId"]) == ("renamed", "NewCard")
    assert places["color.brand"]["state"] == "same"


def test_console_shows_the_same_blocker_as_the_decision(client, engine, signed_in, project, seed_gate):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)

    def blockers():
        gates = client.get(f"/api/v1/projects/{project}/snapshot").json()["gates"]
        return next(gate for gate in gates if gate["gateRunId"] == seeded.gate_run_id)["blockers"]

    assert "design_threads_open" not in blockers()
    client.post(
        _url(seeded),
        json={"targetKind": "component", "targetId": "OldCard", "body": "comment", "digest": digest},
        headers=_headers(signed_in, "open-console"),
    )
    assert "design_threads_open" in blockers()


@pytest.mark.parametrize("text", ["  ", "a\x00b"])
def test_text_that_cannot_be_stored_is_refused(client, engine, signed_in, project, seed_gate, text):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)
    response = client.post(
        _url(seeded),
        json={"targetKind": "component", "targetId": "OldCard", "body": text, "digest": digest},
        headers=_headers(signed_in, "bad-text"),
    )
    assert (response.status_code, response.json()["reasons"]) == (422, ["invalid_comment"])


def test_thread_of_another_project_is_not_found(
    client, engine, signed_in, project, seed_gate, member_project
):
    seeded = seed_gate(project, kind="design")
    _add_design(engine, seeded)
    other = member_project("other-design-threads")
    response = client.get(f"/api/v1/projects/{other}/requests/{seeded.request_id}/design-threads")
    assert (response.status_code, response.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize("first", ("thread", "approval"))
def test_design_thread_and_approval_are_serialized_in_both_orders(
    client, clock, engine, owner, project, seed_gate, first
):
    seeded = seed_gate(project, kind="design")
    digest = _add_design(engine, seeded)
    with engine.begin() as conn:
        conn.execute(
            update(tables.gate)
            .where(tables.gate.c.project_id == project, tables.gate.c.gate_run_id == seeded.gate_run_id)
            .values(digest=digest)
        )
    actor = Actor(id=owner, kind="owner")
    locked, waiting, release = Event(), Event(), Event()

    def call(which: str, is_first: bool):
        with engine.begin() as conn:
            if is_first:
                conn.execute(
                    select(tables.request.c.id)
                    .where(tables.request.c.project_id == project, tables.request.c.id == seeded.request_id)
                    .with_for_update()
                )
                locked.set()
                assert waiting.wait(timeout=5)
                assert release.wait(timeout=5)
            else:
                assert locked.wait(timeout=5)
                waiting.set()
            if which == "thread":
                return open_thread(
                    conn,
                    OpenDesignThreadBody(
                        targetKind="component", targetId="OldCard", body="comment", digest=digest
                    ),
                    actor=actor,
                    project_id=project,
                    request_id=seeded.request_id,
                    now=clock.now,
                )
            return decide(
                conn,
                actor,
                DecisionBody(
                    gateRunId=seeded.gate_run_id,
                    gate=GateKind.DESIGN,
                    revision=1,
                    digest=digest,
                    decision="approve",
                ),
                registry=client.app.state.registry,
                settings=client.app.state.settings,
                project_id=project,
                request_id=seeded.request_id,
                if_match=etag_of(seeded.gate_run_id, 1),
                now=clock.now,
            )

    with ThreadPoolExecutor(2) as pool:
        opened = pool.submit(call, "thread", first == "thread")
        approved = pool.submit(call, "approval", first == "approval")
        assert locked.wait(timeout=5)
        assert waiting.wait(timeout=5)
        release.set()
        outcomes = (opened.result(timeout=10), approved.result(timeout=10))
    assert {type(item).__name__ for item in outcomes} in (
        {"Recorded", "Blocked"},
        {"Recorded", "Stale"},
    )
