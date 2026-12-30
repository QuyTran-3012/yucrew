import uuid

from sqlalchemy import delete, insert, update

from aegisflow.contracts.entities import ApprovalCarryover
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from tests.api.conftest import artifact_row


def test_carried_bases_follow_plan_links_backwards(engine, make_project, make_request, add_gate, owner):
    project = make_project("carried-base")
    request_id = make_request(project, base_sha="c" * 40)
    gate = add_gate(project, request_id, "plan", "feature", status="succeeded")
    attempt_id, approval_id = uuid.uuid4().hex, uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request_id,
                id=attempt_id,
                stage_run_id=gate.gate_run_id,
                generation=1,
                policy_epoch=0,
            )
        )
        artifact_id = conn.execute(
            insert(t.artifact)
            .values(**artifact_row(project, request_id, gate.gate_run_id, attempt_id, "plan"))
            .returning(t.artifact.c.id)
        ).scalar_one()
        conn.execute(
            insert(t.plan).values(
                project_id=project,
                request_id=request_id,
                version=1,
                digest="d" * 64,
                artifact_id=artifact_id,
                payload={"base_sha": "a" * 40},
            )
        )
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                request_id=request_id,
                id=approval_id,
                gate_run_id=gate.gate_run_id,
                gate="plan",
                target_id=request_id,
                revision=1,
                digest="d" * 64,
                decision="approved",
                actor_id=owner,
                active=True,
            )
        )
        carryover_ids = []
        for before, after in (("a" * 40, "b" * 40), ("b" * 40, "c" * 40)):
            payload = ApprovalCarryover(
                approval_id=approval_id,
                gate="plan",
                from_base_sha=before,
                to_base_sha=after,
                changed_paths=(),
                rule_version="v1",
                overlap=(),
                patch_applies=True,
                refactor_ui=False,
            )
            carryover_id = uuid.uuid4().hex
            carryover_ids.append(carryover_id)
            conn.execute(
                insert(t.approval_carryover).values(
                    project_id=project,
                    id=carryover_id,
                    approval_id=approval_id,
                    payload=payload.model_dump(mode="json"),
                )
            )
        assert carried_bases(conn, project, request_id) == ("b" * 40, "a" * 40)
        older_payload = ApprovalCarryover(
            approval_id=approval_id,
            gate="plan",
            from_base_sha="a" * 40,
            to_base_sha="b" * 40,
            changed_paths=(),
            rule_version="v1",
            overlap=(),
            patch_applies=True,
            refactor_ui=False,
        ).model_dump(mode="json")
        conn.execute(
            update(t.approval_carryover)
            .where(
                t.approval_carryover.c.project_id == project, t.approval_carryover.c.id == carryover_ids[0]
            )
            .values(payload={**older_payload, "from_base_sha": "d" * 40, "to_base_sha": "e" * 40})
        )
        assert carried_bases(conn, project, request_id) == ("b" * 40,)
        conn.execute(
            update(t.approval_carryover)
            .where(
                t.approval_carryover.c.project_id == project, t.approval_carryover.c.id == carryover_ids[0]
            )
            .values(payload={**older_payload, "from_base_sha": "c" * 40})
        )
        assert carried_bases(conn, project, request_id) == ("b" * 40,)
        conn.execute(
            update(t.approval_carryover)
            .where(
                t.approval_carryover.c.project_id == project, t.approval_carryover.c.id == carryover_ids[0]
            )
            .values(payload={**older_payload, "gate": "design"})
        )
        assert carried_bases(conn, project, request_id) == ("b" * 40,)
        conn.execute(
            update(t.approval_carryover)
            .where(
                t.approval_carryover.c.project_id == project, t.approval_carryover.c.id == carryover_ids[0]
            )
            .values(payload={"broken": True})
        )
        assert carried_bases(conn, project, request_id) == ("b" * 40,)
        conn.execute(
            insert(t.plan).values(
                project_id=project,
                request_id=request_id,
                version=2,
                digest="e" * 64,
                artifact_id=artifact_id,
                payload={"base_sha": "c" * 40},
            )
        )
        assert carried_bases(conn, project, request_id) == ()
        conn.execute(
            delete(t.plan).where(
                t.plan.c.project_id == project, t.plan.c.request_id == request_id, t.plan.c.version == 2
            )
        )
        assert carried_bases(conn, project, "another-request") == ()
        assert carried_bases(conn, "another-project", request_id) == ()
        conn.execute(update(t.approval).where(t.approval.c.id == approval_id).values(active=False))
        assert carried_bases(conn, project, request_id) == ()
