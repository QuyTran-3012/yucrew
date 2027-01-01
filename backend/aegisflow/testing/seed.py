"""Nạp bộ dữ liệu studio vào một giao dịch hiện có.

Các danh sách được đọc theo thứ tự sau: stage runs và usage records theo cột
identity `seq`; attempts theo `started_at, id`; artifacts theo `created_at, id`;
các danh sách còn lại theo thứ tự JSON (hoặc `id` khi truy vấn cần tie-break).
`steps`, etag, fleet, commandLog và projectName là dữ liệu dẫn xuất, không có cột
riêng. Attempt có `usage` null thì không có dòng usage_record.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, insert, select

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import BLOB_KINDS
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables
from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
from aegisflow.orchestration.registry import load_registry
from aegisflow.runtime.accounts import PROVIDERS


def _at(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value.replace("Z", "+00:00"))


def _stable_id(project_id: str, table: str, position: int) -> str:
    return f"{project_id}-{table}-{position + 1}"


def _actor(value: str, actor_id: str) -> str:
    if value == "owner":
        return actor_id
    raise ValueError(f"unknown_seed_actor:{value}")


def _projects(conn: Connection, snapshots: list[dict[str, Any]], member_of: set[str], actor_id: str) -> None:
    for snapshot in snapshots:
        project_id = snapshot["projectId"]
        conn.execute(insert(tables.project).values(id=project_id, name=snapshot["projectName"]))
        if project_id in member_of:
            conn.execute(insert(tables.project_member).values(project_id=project_id, actor_id=actor_id))
        conn.execute(
            insert(tables.stream_counter).values(project_id=project_id, last_seq=snapshot["streamSeq"])
        )


def _validate_actors(snapshots: list[dict[str, Any]], actor_id: str) -> None:
    for snapshot in snapshots:
        for item in snapshot["gates"]:
            if item.get("approval") is not None:
                _actor(item["actor"], actor_id)
        for item in snapshot["events"]:
            _actor(item["payload"]["actor"], actor_id)


def _requests_and_tasks(conn: Connection, snapshot: dict[str, Any]) -> None:
    project_id = snapshot["projectId"]
    for item in snapshot["requests"]:
        data = item["data"]
        conn.execute(
            insert(tables.request).values(
                project_id=project_id,
                id=data["request_id"],
                key=data["key"],
                title=item["title"],
                description=item["description"],
                workflow=item["workflow"],
                touches_ui=item["flags"]["touches_ui"],
                touches_backend=item["flags"]["touches_backend"],
                has_approved_baseline=item["flags"]["has_approved_baseline"],
                design_choice=item["flags"].get("design_choice"),
                design_scope=item["flags"].get("design"),
                intake_facts={"large": item["flags"]["design_large"]}
                if item["flags"].get("design_large") is not None
                else None,
                design_review_state=item["designReview"]["state"]
                if item["designReview"]["state"] != "not_needed"
                else None,
                draft=item["draft"],
                status=data["status"],
                previous_status=item["previousStatus"],
                revision=data["revision"],
                cursor=item["cursor"],
                current_stage_id=item["currentStageId"],
                base_sha=item["baseSha"],
                head_sha=item["headSha"],
                design_feedback=item["designFeedback"],
                merge=item["merge"],
                created_at=_at(item["createdAt"]),
                updated_at=_at(item["updatedAt"]),
            )
        )
    for item in snapshot["tasks"]:
        data = item["data"]
        conn.execute(
            insert(tables.task).values(
                project_id=project_id,
                id=data["task_id"],
                request_id=data["request_id"],
                key=data["key"],
                title=item["title"],
                status=data["status"],
                revision=data["revision"],
                token_estimate=item["tokenEstimate"]["value"],
                retry_kind=item["retryKind"],
                retry_temporary=item["retryCounts"]["temporary"],
                retry_fix=item["retryCounts"]["fix"],
                retry_scope=item["retryCounts"]["scope"],
                reconciled=item["reconciled"],
                reserved_tokens=item["reservedTokens"],
                pending_tokens=item["pendingTokens"],
            )
        )


def _runs_attempts_and_checkpoints(conn: Connection, snapshot: dict[str, Any]) -> None:
    project_id = snapshot["projectId"]
    for item in snapshot["stageRuns"]:
        values = dict(item["data"])
        values["project_id"] = project_id
        values["id"] = values.pop("stage_run_id")
        if values["status"] == "skipped":
            values["reason"] = "seed_data"
        conn.execute(insert(tables.stage_run).values(**values))
    usage_position = 0
    for item in snapshot["attempts"]:
        data = item["data"]
        checkpoint = item["checkpoint"]
        if checkpoint is not None:
            conn.execute(
                insert(tables.system_record).values(
                    project_id=project_id,
                    id=checkpoint["record_id"],
                    request_id=next(
                        run["data"]["request_id"]
                        for run in snapshot["stageRuns"]
                        if run["data"]["stage_run_id"] == checkpoint["stage_run_id"]
                    ),
                    kind=checkpoint["kind"],
                    producer=checkpoint["producer"],
                    payload=checkpoint,
                )
            )
        conn.execute(
            insert(tables.attempt).values(
                project_id=project_id,
                id=data["attempt_id"],
                stage_run_id=data["stage_run_id"],
                request_id=next(
                    run["data"]["request_id"]
                    for run in snapshot["stageRuns"]
                    if run["data"]["stage_run_id"] == data["stage_run_id"]
                ),
                revision=item["revision"],
                generation=data["generation"],
                policy_epoch=data["policy_epoch"],
                lease_expires_at=_at(data["lease_expires_at"]),
                cli=data["cli"],
                model=data["model"],
                error_kind=data["error_kind"],
                started_at=_at(item["startedAt"]),
                ended_at=_at(item["endedAt"]),
                executor="simulated",
                outcome=("failed" if data["error_kind"] else "passed") if item["endedAt"] else None,
                budget=item["budget"],
                commands=item["commands"],
                input_artifact_ids=item["inputArtifactIds"],
                output_artifact_ids=item["outputArtifactIds"],
                reserved_tokens=item["reservedTokens"],
                pending_tokens=item["pendingTokens"],
                checkpoint_id=None if checkpoint is None else checkpoint["record_id"],
            )
        )
        for usage in item["usage"] or ():
            conn.execute(
                insert(tables.usage_record).values(
                    project_id=project_id,
                    id=usage.get("usage_id") or _stable_id(project_id, "usage", usage_position),
                    attempt_id=data["attempt_id"],
                    provider=usage["provider"],
                    source_namespace=usage["source_namespace"],
                    provider_call_id=usage["provider_call_id"],
                    payload=usage,
                )
            )
            usage_position += 1


def _artifacts_and_documents(conn: Connection, store: BlobStore, snapshot: dict[str, Any]) -> None:
    project_id = snapshot["projectId"]
    for item in snapshot["artifacts"]:
        data = item["data"]
        value = item["content"]["value"]
        if data["kind"] in BLOB_KINDS:
            blob = str(value).encode()
            content = None
        else:
            blob = canonical_json(value)
            content = value
        blob_sha = store.write(blob)
        conn.execute(
            insert(tables.artifact).values(
                project_id=project_id,
                id=data["id"],
                request_id=data["request_id"],
                task_id=data["task_id"],
                stage_run_id=data["stage_run_id"],
                attempt_id=data["attempt_id"],
                kind=data["kind"],
                schema_version=data["schema_version"],
                scope=data["scope"],
                base_sha=data["base_sha"],
                head_sha=data["head_sha"],
                snapshot_id=data["snapshot_id"],
                sha256=data["sha256"],
                revision=item["revision"],
                blob_sha256=blob_sha,
                size_bytes=len(blob),
                media_type="text/plain" if data["kind"] in BLOB_KINDS else "application/json",
                content=content,
                producer="worker",
                created_at=_at(data["created_at"]),
            )
        )
    for item in snapshot["requests"]:
        data = item["data"]
        for plan in item["plans"]:
            payload = plan["data"]
            conn.execute(
                insert(tables.plan).values(
                    project_id=project_id,
                    request_id=data["request_id"],
                    version=payload["version"],
                    digest=payload["digest"],
                    payload=payload,
                    artifact_id=plan["artifactId"],
                    created_at=_at(plan["createdAt"]),
                )
            )
        for design in item["designs"]:
            conn.execute(
                insert(tables.design_revision).values(
                    project_id=project_id,
                    request_id=data["request_id"],
                    revision=design["revision"],
                    digest=design["digest"],
                    artifact_ids=design["artifactIds"],
                    feedback=design["feedback"],
                    created_at=_at(design["createdAt"]),
                )
            )


def _account_id(project_id: str, kind: str, position: int) -> str:
    """Tên thư mục tài khoản: đúng 32 ký tự hex."""
    return hashlib.sha256(_stable_id(project_id, kind, position).encode()).hexdigest()[:32]


def _plan_scope(conn: Connection, project_id: str, item: dict[str, Any]) -> dict[str, Any]:
    """Cổng Plan đang mở có sẵn phạm vi CLI, như cổng do máy chạy mở."""
    plan = tables.plan
    if item["gate"] != "plan" or item.get("closedAt") is not None:
        return {}
    latest = conn.execute(
        select(plan)
        .where(plan.c.project_id == project_id, plan.c.request_id == item["requestId"])
        .order_by(plan.c.version.desc())
        .limit(1)
    ).first()
    if latest is None:
        return {}
    registry = load_registry(Path(__file__).resolve().parents[3])
    return gate_scope(conn, registry, latest, enabled_clis(conn))


def _gates_and_derived(conn: Connection, snapshot: dict[str, Any], actor_id: str) -> None:
    project_id = snapshot["projectId"]
    for item in snapshot["gates"]:
        conn.execute(
            insert(tables.gate).values(
                project_id=project_id,
                gate_run_id=item["gateRunId"],
                request_id=item["requestId"],
                kind=item["gate"],
                target_revision=item["targetRevision"],
                revision=item["revision"],
                digest=item["digest"],
                blockers=item["blockers"],
                opened_at=_at(item["openedAt"]),
                closed_at=_at(item.get("closedAt")),
                closed_reason=item.get("closedReason"),
                **_plan_scope(conn, project_id, item),
            )
        )
        approval = item.get("approval")
        if approval is not None:
            conn.execute(
                insert(tables.approval).values(
                    project_id=project_id,
                    id=item["decisionId"],
                    request_id=approval["request_id"],
                    gate_run_id=approval["gate_run_id"],
                    gate=approval["gate"],
                    target_id=approval["target_id"],
                    revision=approval["revision"],
                    digest=approval["digest"],
                    decision=approval["decision"],
                    actor_id=_actor(item["actor"], actor_id),
                    repo=approval["repo"],
                    pr_number=approval["pr_number"],
                    target_branch=approval["target_branch"],
                    base_sha=approval["base_sha"],
                    head_sha=approval["head_sha"],
                    evidence_digest=approval["evidence_digest"],
                    comment=item["comment"],
                    decided_at=_at(item["decidedAt"]),
                    active=item["active"],
                )
            )
    carryover_position = 0
    for request in snapshot["requests"]:
        for carryover in request["carryovers"]:
            conn.execute(
                insert(tables.approval_carryover).values(
                    project_id=project_id,
                    id=carryover.get("id", _stable_id(project_id, "approval_carryover", carryover_position)),
                    approval_id=carryover["data"]["approval_id"],
                    revision=carryover["revision"],
                    payload=carryover["data"],
                )
            )
            carryover_position += 1
    for table_name, key in (
        ("request_diff", "diffs"),
        ("pr_check", "prChecks"),
        ("manager_decision", "managerDecisions"),
    ):
        table = getattr(tables, table_name)
        for position, item in enumerate(snapshot[key]):
            values = dict(item)
            values["project_id"] = project_id
            values["request_id"] = values.pop("requestId")
            values["id"] = values.pop("id", _stable_id(project_id, table_name, position))
            values.pop("etag", None)
            if table_name == "request_diff":
                values["head_sha"] = values.pop("headSha")
                if "createdAt" in values:
                    values["created_at"] = _at(values.pop("createdAt"))
            elif table_name == "pr_check":
                values["head_sha"] = values.pop("headSha")
                if "createdAt" in values:
                    values["created_at"] = _at(values.pop("createdAt"))
            else:
                values["at"] = _at(values.pop("at"))
                values["remaining_retries"] = values.pop("remainingRetries")
            if table_name == "manager_decision" and values["code"] == "route_chosen":
                attempt = next(
                    a
                    for a in snapshot["attempts"]
                    if a.get("route") is not None
                    and any(
                        r["data"]["stage_run_id"] == a["data"]["stage_run_id"]
                        and r["data"]["request_id"] == values["request_id"]
                        for r in snapshot["stageRuns"]
                    )
                )
                route = attempt["route"]
                account_id = _account_id(project_id, "route_account", position)
                conn.execute(
                    insert(tables.runtime_account).values(
                        id=account_id,
                        provider=PROVIDERS[attempt["data"]["cli"]],
                        label=attempt["accountLabel"],
                        status="revoked",
                        revoked_at=values["at"],
                        position=position,
                    )
                )
                skipped = []
                for index, entry in enumerate(route["skipped"]):
                    key = entry["cli"]
                    if entry["accountLabel"] is not None:
                        key = _account_id(project_id, "route_skipped", index)
                        conn.execute(
                            insert(tables.runtime_account).values(
                                id=key,
                                provider=PROVIDERS[entry["cli"]],
                                label=entry["accountLabel"],
                                status="revoked",
                                revoked_at=values["at"],
                                position=index,
                            )
                        )
                    skipped.append((key, entry["code"]))
                values.update(
                    attempt_id=attempt["data"]["attempt_id"],
                    stage_run_id=attempt["data"]["stage_run_id"],
                    after={"account_id": account_id, "reason": route["reason"], "skipped": skipped},
                )
            conn.execute(insert(table).values(**values))
    for event_item in snapshot["events"]:
        payload = event_item["payload"]
        conn.execute(
            insert(tables.event).values(
                project_id=project_id,
                stream_seq=event_item["stream_seq"],
                schema_version=event_item["schema_version"],
                type=event_item["type"],
                payload=payload,
                attempt_id=event_item["attempt_id"],
                generation=event_item["generation"],
                policy_epoch=event_item["policy_epoch"],
                actor_id=_actor(payload["actor"], actor_id),
                created_at=_at(payload["at"]),
            )
        )


def seed(
    conn: Connection,
    store: BlobStore,
    snapshots: list[dict],
    *,
    member_of: set[str],
    actor_id: str,
) -> None:
    """Chèn toàn bộ snapshot vào giao dịch của caller; không commit/rollback.

    IDs có sẵn được giữ nguyên. Diff, PR check, manager decision và carryover
    thiếu ID dùng ID ổn định từ project, bảng và vị trí. Approval carryover
    được giữ trong `approval_carryover.payload` khi snapshot có carryovers.
    """
    _validate_actors(snapshots, actor_id)
    _projects(conn, snapshots, member_of, actor_id)
    for snapshot in snapshots:
        _requests_and_tasks(conn, snapshot)
        _runs_attempts_and_checkpoints(conn, snapshot)
        _artifacts_and_documents(conn, store, snapshot)
        _gates_and_derived(conn, snapshot, actor_id)
