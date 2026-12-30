from uuid import uuid4

from sqlalchemy import insert

from aegisflow.db import tables as t


def test_empty_delivery_and_access(client, signed_in, member_project, make_project, make_request):
    project = member_project("Delivery")
    request_id = make_request(project)
    path = f"/api/v1/projects/{project}/requests/{request_id}/delivery"
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["mode"] == "none"
    assert response.json()["push"]["state"] == "none"
    hidden = make_project("Hidden")
    foreign = make_request(hidden)
    assert client.get(f"/api/v1/projects/{project}/requests/{foreign}/delivery").status_code == 404
    assert client.get(f"/api/v1/projects/{project}/requests/%00/delivery").status_code == 404


def test_receipt_and_previous_head(client, signed_in, member_project, make_request, engine):
    project = member_project("Receipt")
    head = "b" * 40
    request_id = make_request(project, head_sha=head)
    with engine.begin() as conn:
        for kind, sha, status, receipt in (
            ("push", "a" * 40, "confirmed", {}),
            (
                "pull_request",
                head,
                "confirmed",
                {
                    "owner": "acme",
                    "name": "repo",
                    "number": 4,
                    "url": "https://evil.example/acme/repo/pull/4",
                },
            ),
        ):
            conn.execute(
                insert(t.external_operation).values(
                    project_id=project,
                    id=uuid4().hex,
                    request_id=request_id,
                    kind=kind,
                    head_sha=sha,
                    status=status,
                    receipt=receipt,
                )
            )
    view = client.get(f"/api/v1/projects/{project}/requests/{request_id}/delivery").json()
    assert view["mode"] == "real"
    assert view["push"]["state"] == "none"
    assert view["push"]["previousHeadSha"] == "a" * 40
    assert view["pull"]["state"] == "confirmed"
    assert view["number"] == 4
    assert view["url"] is None
    assert view["repository"] == "acme/repo"
    assert view["mergeSupported"] is False


def test_operation_states_and_incomplete_receipt(client, signed_in, member_project, make_request, engine):
    from sqlalchemy import update

    project = member_project("States")
    head = "c" * 40
    request_id = make_request(project, head_sha=head)
    operation_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id=operation_id,
                request_id=request_id,
                kind="push",
                head_sha=head,
                status="intended",
                receipt={},
            )
        )
    path = f"/api/v1/projects/{project}/requests/{request_id}/delivery"
    for state in ("intended", "confirmed", "failed", "unknown"):
        with engine.begin() as conn:
            conn.execute(
                update(t.external_operation)
                .where(t.external_operation.c.id == operation_id)
                .values(status=state)
            )
        view = client.get(path).json()
        assert view["push"]["state"] == state
        assert view["repository"] is None
        assert view["branch"] is None
        assert view["number"] is None
        assert view["url"] is None


def test_simulated_pr_artifact(client, signed_in, member_project, seed_gate, add_artifact):
    project = member_project("Simulated")
    seed = seed_gate(project)
    add_artifact(seed, "pr", {})
    response = client.get(f"/api/v1/projects/{project}/requests/{seed.request_id}/delivery")
    assert response.status_code == 200
    assert response.json()["mode"] == "simulated"
    assert response.json()["mergeSupported"] is True


def test_open_delivery_commands_queries_and_sweeps(
    client, signed_in, member_project, make_request, engine, app
):
    from sqlalchemy import select

    from aegisflow.db.engine import etag_of
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.recovery import scan_expired, sweep_unknown
    from aegisflow.orchestration.relay import redeliver

    project = member_project("Open delivery")
    head = "d" * 40
    request_id = make_request(project, status="pr_open", head_sha=head)
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id=uuid4().hex,
                request_id=request_id,
                kind="pull_request",
                head_sha=head,
                status="confirmed",
                receipt={},
            )
        )
    base = f"/api/v1/projects/{project}"
    for path in (
        f"{base}/snapshot",
        f"{base}/requests",
        f"{base}/requests/{request_id}",
        f"{base}/requests/{request_id}/delivery",
    ):
        assert client.get(path).status_code == 200
    with engine.connect() as conn:
        assert all(item.request_id != request_id for item in scan_expired(conn))
    sweep_unknown(engine, policy=EnginePolicy())
    redeliver(engine, app.state.registry)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert row.status == "pr_open"
        assert conn.execute(select(t.gate).where(t.gate.c.request_id == request_id)).all() == []
        assert conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request_id)).all() == []
    headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(request_id, row.revision)}
    retry = client.post(
        f"{base}/requests/{request_id}/retry", json={"revision": row.revision}, headers=headers
    )
    assert retry.status_code == 422
    assert retry.json()["reasons"] == ["not_applicable"]
    headers["Idempotency-Key"] = uuid4().hex
    cancel = client.post(
        f"{base}/requests/{request_id}/cancel", json={"revision": row.revision}, headers=headers
    )
    assert cancel.status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == request_id)) == "cancelled"


def test_failure_reason_and_valid_url(client, signed_in, member_project, make_request, engine, app):
    project = member_project("Failure")
    head = "e" * 40
    request_id = make_request(project, head_sha=head)
    stage = next(
        name
        for name, definition in app.state.registry.stages.items()
        if any(output.name == "pr" for output in definition.all_outputs)
    )
    run_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request_id,
                id=run_id,
                stage_id=stage,
                scope="request",
                revision=1,
                status="failed",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request_id,
                stage_run_id=run_id,
                id=uuid4().hex,
                generation=1,
                policy_epoch=0,
                error_kind="auth",
            )
        )
        for kind, state, receipt in (
            ("push", "confirmed", {"owner": "acme", "name": "repo", "branch": "feature"}),
            (
                "pull_request",
                "failed",
                {"owner": "acme", "name": "repo", "number": 3, "url": "https://github.com/acme/repo/pull/3"},
            ),
        ):
            conn.execute(
                insert(t.external_operation).values(
                    project_id=project,
                    id=uuid4().hex,
                    request_id=request_id,
                    kind=kind,
                    head_sha=head,
                    status=state,
                    receipt=receipt,
                )
            )
    view = client.get(f"/api/v1/projects/{project}/requests/{request_id}/delivery").json()
    assert view["reason"] == "auth"
    assert view["push"]["state"] == "confirmed"
    assert view["pull"]["state"] == "failed"
    assert view["url"] == "https://github.com/acme/repo/pull/3"


def test_check_event_uses_current_head(client, signed_in, member_project, make_request, engine):
    from aegisflow.events import append_event

    project = member_project("Checks")
    head = "b" * 40
    request_id = make_request(project, head_sha=head)
    with engine.begin() as conn:
        for sha, reason in ((head, "base_moved"), ("a" * 40, "head_changed")):
            append_event(
                conn,
                project,
                "delivery.checks_changed",
                {
                    "requestId": request_id,
                    "headSha": sha,
                    "checks": {},
                    "reasons": [reason],
                    "at": "2026-12-24T00:00:00+00:00",
                },
                actor_id=None,
            )
    view = client.get(f"/api/v1/projects/{project}/requests/{request_id}/delivery").json()
    assert view["mergeReasons"] == ["base_moved"]
    assert view["checkedAt"] == "2026-12-24T00:00:00Z"


def test_merge_close_and_carryover_are_scoped_and_redacted(
    client, signed_in, member_project, make_request, engine, seed_gate
):
    from sqlalchemy import select, update

    project = member_project("Merge view")
    head = "f" * 40
    request_id = make_request(project, head_sha=head)
    other_id = make_request(project, head_sha="e" * 40)
    close_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == request_id)
            .values(
                merge={
                    "state": "waiting_github",
                    "sha": None,
                    "reasons": ["base_moved"],
                    "checkedAt": "2026-12-24T00:00:00+00:00",
                    "source": None,
                    "verification": None,
                }
            )
        )
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id=uuid4().hex,
                request_id=other_id,
                kind="merge",
                head_sha="e" * 40,
                status="intended",
                receipt={},
            )
        )
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id=close_id,
                request_id=request_id,
                kind="close_pr",
                head_sha=head,
                status="failed",
                settled_at="2026-12-24T00:01:00Z",
                receipt={"code": "forbidden", "reason": "owner supplied text"},
            )
        )
    view = client.get(f"/api/v1/projects/{project}/requests/{request_id}/delivery").json()
    assert view["merge"]["state"] == "waiting"
    assert view["merge"]["source"] is None
    assert "base_moved" in view["mergeReasons"]
    assert view["close"] == {"state": "failed", "code": "forbidden", "settledAt": "2026-12-24T00:01:00Z"}
    assert view["carriedApprovals"] == []
    assert "owner supplied text" not in str(view) and "private/path" not in str(view)
    other_merge_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.request_id == other_id)
            .values(id=other_merge_id, status="intended")
        )
    path = f"/api/v1/projects/{project}/requests/{request_id}/delivery"
    assert client.get(path).json()["merge"]["state"] == "waiting"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.id == other_merge_id)
            .values(status="failed")
        )
    merge_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id=merge_id,
                request_id=request_id,
                kind="merge",
                head_sha=head,
                status="intended",
                receipt={},
            )
        )
    assert client.get(path).json()["merge"]["state"] == "merging"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == merge_id).values(status="unknown")
        )
    assert client.get(path).json()["merge"]["state"] == "unknown"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == merge_id).values(status="failed")
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == request_id)
            .values(
                merge={
                    "state": "merged",
                    "sha": "c" * 40,
                    "source": "external",
                    "verification": "external_unverified",
                    "checkedAt": "2026-12-24T00:02:00+00:00",
                }
            )
        )
    merged = client.get(path).json()["merge"]
    assert merged["state"] == "merged"
    assert merged["source"] == "external"
    assert merged["verification"] == "external_unverified"
    seeded = seed_gate(project)
    with engine.begin() as conn:
        approval_id = uuid4().hex
        actor_id = conn.scalar(select(t.actor.c.id).limit(1))
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id=approval_id,
                request_id=seeded.request_id,
                gate_run_id=seeded.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=seeded.digest,
                decision="approved",
                actor_id=actor_id,
            )
        )
        conn.execute(
            insert(t.approval_carryover).values(
                project_id=project,
                id=uuid4().hex,
                approval_id=approval_id,
                payload={"gate": "plan", "changed_paths": ["private/path"]},
            )
        )
    broken = client.get(f"/api/v1/projects/{project}/requests/{seeded.request_id}/delivery").json()
    assert broken["carriedApprovals"] == []
