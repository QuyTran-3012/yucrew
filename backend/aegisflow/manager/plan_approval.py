"""Một cửa kiểm duyệt plan; chứng cứ chia nhỏ nằm ngoài dữ liệu agent."""

from typing import NamedTuple

from pydantic import ValidationError
from sqlalchemy import Row, insert, select, tuple_
from sqlalchemy.engine import Connection

from aegisflow.contracts.artifacts import Plan, SystemDesign
from aegisflow.contracts.base import Contract, GitSha, Id, Revision, Sha256, TaskKey, digest_of
from aegisflow.db import tables as t
from aegisflow.manager.design_bundle import bundles, current_design, current_designs
from aegisflow.manager.refine import Piece, Refused, TaskStates, refine


class Refinement(Contract):
    case_id: Id
    task_key: TaskKey
    pieces: tuple[Piece, ...]
    task_states: TaskStates


class Derivation(Contract):
    derived_from: Sha256
    approval_id: Id
    root_version: Revision
    base_sha: GitSha
    chain: tuple[Refinement, ...]


class ApprovedPlan(NamedTuple):
    plan: Row
    root: Row
    approval: Row


def approved_plans(
    conn: Connection, keys: tuple[tuple[str, str], ...]
) -> dict[tuple[str, str], ApprovedPlan]:
    """Nạp theo lô cho trang danh sách, không truy vấn từng request."""
    if not keys:
        return {}
    plans: dict[tuple[str, str], list[Row]] = {}
    for row in conn.execute(
        select(t.plan)
        .where(tuple_(t.plan.c.project_id, t.plan.c.request_id).in_(keys))
        .order_by(t.plan.c.version)
    ):
        plans.setdefault((row.project_id, row.request_id), []).append(row)
    approvals = {}
    for row in conn.execute(
        select(t.approval)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.approval.c.project_id)
            & (t.stage_run.c.id == t.approval.c.gate_run_id),
        )
        .where(
            tuple_(t.approval.c.project_id, t.approval.c.request_id).in_(keys), t.approval.c.gate == "plan"
        )
        .order_by(t.stage_run.c.seq)
    ):
        approvals[row.project_id, row.request_id] = row
    bases = {
        (row.project_id, row.id): row.base_sha
        for row in conn.execute(
            select(t.request.c.project_id, t.request.c.id, t.request.c.base_sha).where(
                tuple_(t.request.c.project_id, t.request.c.id).in_(keys)
            )
        )
    }
    result = {}
    current_bundles = bundles(conn, keys)
    designs = current_designs(conn, keys)
    for key, rows in plans.items():
        approval = approvals.get(key)
        if approval is not None and approval.design_bundle is None and rows[-1].payload.get("design_digest"):
            continue
        if (
            approval is not None
            and approval.design_bundle is not None
            and (approval.design_bundle != current_bundles.get(key, {}))
        ):
            continue
        if approval is not None and approval.design_bundle is not None:
            try:
                value = Plan.model_validate(rows[-1].payload)
                if value.digest != rows[-1].digest or digest_of(value, {"digest"}) != value.digest:
                    continue
            except (ValidationError, ValueError, TypeError):
                continue
        design = designs.get(key) if rows[-1].payload.get("design_digest") else None
        accepted = _validate(rows, approval, bases.get(key), design)
        if accepted is not None:
            result[key] = accepted
    return result


def approved_plan(
    conn: Connection, project_id: str, request_id: str, *, version: int | None = None
) -> ApprovedPlan | None:
    accepted = approved_plans(conn, ((project_id, request_id),)).get((project_id, request_id))
    return (
        accepted if accepted is not None and (version is None or accepted.plan.version == version) else None
    )


def _validate(
    plans: list[Row], approval: Row | None, base: str | None, design: SystemDesign | None = None
) -> ApprovedPlan | None:
    # Không tìm lùi: từ chối/thay thế mới nhất luôn cắt chuỗi.
    latest = plans[-1]
    if approval is None or not approval.active or approval.decision != "approved":
        return None
    if approval.revision == latest.version and approval.digest == latest.digest:
        return ApprovedPlan(latest, latest, approval)
    if latest.derived_from is None:
        return None
    try:
        proof = Derivation.model_validate(latest.derived_from)
        if (
            not proof.chain
            or proof.approval_id != approval.id
            or proof.derived_from != approval.digest
            or proof.root_version != approval.revision
            or proof.base_sha != base
        ):
            return None
        root, _ = _replay(plans, latest, design)
        if root.version != proof.root_version or root.digest != proof.derived_from:
            return None
        return ApprovedPlan(latest, root, approval)
    except (ValidationError, ValueError, TypeError, KeyError, RecursionError):
        return None


def _replay(plans: list[Row], latest: Row, design: SystemDesign | None = None) -> tuple[Row, dict[str, int]]:
    if latest.derived_from is None:
        value = Plan.model_validate(latest.payload)
        return latest, {task.key: 0 for task in value.tasks}
    proof = Derivation.model_validate(latest.derived_from)
    chain = [row for row in plans if proof.root_version <= row.version <= latest.version]
    if not proof.chain or len(chain) != len(proof.chain) + 1 or chain[0].version != proof.root_version:
        raise ValueError("derivation_invalid")
    root = chain[0]
    if root.digest != proof.derived_from:
        raise ValueError("derivation_invalid")
    # Duyệt mới cắt quyền cũ nhưng không xóa lịch sử khóa hay độ sâu task.
    _, depths = _replay(plans, root, design)
    value = Plan.model_validate(root.payload)
    previous_keys = set(depths)
    for index, link in enumerate(proof.chain):
        current, following = chain[index : index + 2]
        if (
            value.version != current.version
            or value.digest != current.digest
            or value.digest != digest_of(value, {"digest"})
        ):
            raise ValueError("derivation_invalid")
        history = {state.key: state for state in link.task_states.tasks}
        if not previous_keys <= history.keys() or any(
            history.get(key) is None or history[key].depth != depth for key, depth in depths.items()
        ):
            raise ValueError("derivation_invalid")
        result = refine(value, link.task_key, link.pieces, link.task_states, design=design)
        if (
            not isinstance(result, Plan)
            or result.version != following.version
            or result.digest != following.digest
            or result.model_dump(mode="json") != following.payload
        ):
            raise ValueError("derivation_invalid")
        expected = proof.model_copy(update={"chain": proof.chain[: index + 1]})
        if following.derived_from != expected.model_dump(mode="json"):
            raise ValueError("derivation_invalid")
        for key, state in history.items():
            depths.setdefault(key, state.depth)
        new_keys = {task.key for task in result.tasks} - {task.key for task in value.tasks}
        for key in new_keys:
            depths[key] = depths[link.task_key] + 1
        previous_keys = set(history) | new_keys
        value = result
    return root, depths


def persist_refinement(
    conn: Connection,
    project_id: str,
    request_id: str,
    case_id: str,
    task_key: str,
    pieces: tuple[Piece, ...],
    task_states: TaskStates,
) -> Plan | Refused:
    """Bên gọi giữ khóa request/fence và ghi quyết định trong cùng giao dịch."""
    approved = approved_plan(conn, project_id, request_id)
    if approved is None:
        return Refused(code="approval_required")
    latest, root, approval = approved
    case = conn.execute(
        select(t.manager_case.c.id)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.manager_case.c.project_id)
            & (t.stage_run.c.id == t.manager_case.c.stage_run_id),
        )
        .join(
            t.task,
            (t.task.c.project_id == t.manager_case.c.project_id) & (t.task.c.id == t.manager_case.c.task_id),
        )
        .where(
            t.manager_case.c.project_id == project_id,
            t.manager_case.c.request_id == request_id,
            t.manager_case.c.id == case_id,
            t.stage_run.c.plan_version == latest.version,
            t.stage_run.c.status == "failed",
            t.task.c.key == task_key,
            t.task.c.status.in_(("failed", "blocked")),
        )
    ).first()
    if case is None:
        return Refused(code="task_state")
    value = Plan.model_validate(latest.payload)
    design = current_design(conn, project_id, request_id) if value.design_digest is not None else None
    result = refine(value, task_key, pieces, task_states, design=design)
    if not isinstance(result, Plan):
        return result
    base = conn.scalar(
        select(t.request.c.base_sha).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
    )
    if base is None or base != value.base_sha:
        return Refused(code="stale_revision")
    previous = (
        Derivation.model_validate(latest.derived_from)
        if latest.version != root.version and latest.derived_from is not None
        else None
    )
    proof = Derivation(
        derived_from=root.digest,
        approval_id=approval.id,
        root_version=root.version,
        base_sha=base,
        chain=(
            *(previous.chain if previous else ()),
            Refinement(case_id=case_id, task_key=task_key, pieces=pieces, task_states=task_states),
        ),
    )
    # Kiểm toàn chuỗi trước khi ghi, kể cả lịch sử khóa/depth do bên gọi cấp.
    with conn.begin_nested() as transaction:
        conn.execute(
            insert(t.plan).values(
                project_id=project_id,
                request_id=request_id,
                version=result.version,
                digest=result.digest,
                payload=result.model_dump(mode="json"),
                artifact_id=latest.artifact_id,
                derived_from=proof.model_dump(mode="json"),
            )
        )
        if approved_plan(conn, project_id, request_id) is None:
            transaction.rollback()
            return Refused(code="derivation_invalid")
    return result


def inherited_versions(conn: Connection, project_id: str, request_id: str, version: int) -> tuple[int, ...]:
    """Chỉ mang kết quả cũ qua các bước chia nhỏ đã phát lại thành công."""
    rows = conn.execute(
        select(t.plan)
        .where(
            t.plan.c.project_id == project_id,
            t.plan.c.request_id == request_id,
        )
        .order_by(t.plan.c.version)
    ).all()
    latest = next((row for row in rows if row.version == version), None)
    if latest is None or latest.derived_from is None:
        return (version,)
    if approved_plan(conn, project_id, request_id, version=version) is None:
        return (version,)
    cursor = latest
    while cursor.derived_from is not None:
        design = current_design(conn, project_id, request_id) if cursor.payload.get("design_digest") else None
        cursor, _ = _replay(list(rows), cursor, design)
    return tuple(row.version for row in rows if cursor.version <= row.version <= version)
