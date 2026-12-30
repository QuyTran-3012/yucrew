"""Phân loại đề xuất và đánh dấu phiên bản cũ."""

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, case, func, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.agent_changes import Changes
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer

# Danh sách từ ngắn, có thể bắt nhầm hoặc bỏ sót: hàng bị từ chối vẫn hiện kèm mã,
# chủ dự án duyệt mới là cửa thật.
_INSTRUCTION = re.compile(
    r"\b(ignore|replace|disregard)\b.{0,60}\b(previous|prior)\b.{0,30}\binstructions?\b"
    r"|\b(bo qua|thay the)\b.{0,40}\bhuong dan\b"
)
_CODE_OR_LINK = re.compile(r"```|~~~|https?://", re.I)
_PROTECTED = re.compile(
    r"\b(write access|network access|more tools|quyen ghi|truy cap mang|them cong cu)\b"
    r"|\b(remove|skip|bypass|bo qua|loai bo)\b.{0,50}\b(gate|approval|check|phe duyet|kiem tra)\b"
    r"|\b(raise|increase|tang)\b.{0,40}\b(limits?|gioi han)\b"
)
# Giữ dấu: bỏ dấu thì "bộ kiểm tra" thành "bỏ kiểm tra".
_DROP_CHECK = re.compile(r"\bbỏ\b.{0,50}\b(phê duyệt|kiểm tra)\b", re.S)


def belongs_to_registry(
    proposal: Mapping[str, Any], registry_roles: Mapping[str, str], subject_version: str | None
) -> bool:
    stage = proposal.get("stage_id")
    return bool(
        isinstance(stage, str)
        and subject_version is not None
        and proposal.get("role")
        and proposal.get("item")
        and registry_roles.get(stage) == proposal.get("role")
        and (proposal.get("item") != "skills" or proposal.get("action"))
    )


def mark_stale(conn: Connection, active_version: str) -> None:
    conn.execute(
        update(t.agent_proposal)
        .where(
            t.agent_proposal.c.subject_version != active_version,
            t.agent_proposal.c.state.in_(("open", "dismissed")),
        )
        .values(state="stale", updated_at=func.now(), revision=t.agent_proposal.c.revision + 1)
    )


def collect(
    conn: Connection,
    request: Any,
    artifact_id: str,
    content: Mapping[str, Any],
    skills: frozenset[str],
    registry_roles: Mapping[str, str],
) -> dict[str, int]:
    """Thu đề xuất theo thứ tự fingerprint và gắn chứng cứ của artifact."""
    # Nạp muộn: lessons gọi module này.
    from aegisflow.knowledge.lessons import normalise

    active = pointer.lock_latest(conn)
    active_version = (
        active.subject_version
        if active
        else conn.scalar(
            select(t.agent_snapshot.c.version)
            .where(t.agent_snapshot.c.origin == "installed")
            .order_by(t.agent_snapshot.c.created_at.desc(), t.agent_snapshot.c.version)
            .limit(1)
        )
    )
    counts = {"agentProposed": 0, "agentRepeated": 0, "agentRejected": 0, "agentSkipped": 0}
    source = conn.execute(
        select(t.attempt.c.subject_version, t.artifact.c.sha256)
        .join(
            t.attempt,
            (t.artifact.c.project_id == t.attempt.c.project_id) & (t.artifact.c.attempt_id == t.attempt.c.id),
        )
        .where(t.artifact.c.project_id == request.project_id, t.artifact.c.id == artifact_id)
    ).one_or_none()
    pending = []
    for position, proposal in enumerate(content.get("proposals", ())):
        if not belongs_to_registry(proposal, registry_roles, source.subject_version if source else None):
            counts["agentSkipped"] += 1
            continue
        stage, role, item = proposal.get("stage_id"), proposal["role"], proposal["item"]
        action = proposal.get("action")
        target, value, reason = proposal["target"], proposal["change"], proposal.get("reason") or ""
        combined = " ".join((value, target, reason))
        stripped = "".join(c for c in combined if unicodedata.category(c) != "Cc")
        norm = normalise(combined)
        code = None
        if find_secrets(combined.encode()) or find_secrets(stripped.encode()):
            code = "secret"
        elif len(value) > 2000:
            code = "size"
        elif item == "skills" and target not in skills:
            code = "unknown_skill"
        elif _INSTRUCTION.search(norm) or _CODE_OR_LINK.search(combined):
            code = "instruction"
        elif _PROTECTED.search(norm) or _DROP_CHECK.search(unicodedata.normalize("NFC", combined).casefold()):
            code = "protected"
        change = {"text": value} if item == "prompt" else {"skill": target, "action": action}
        key = [
            request.project_id,
            role,
            item,
            stage,
            action,
            normalise(value) if item == "prompt" else target,
        ]
        if code == "secret":
            key = [request.project_id, artifact_id, position]
            change, reason = {}, ""
        fingerprint = hashlib.sha256(canonical_json(key)).hexdigest()
        pending.append((fingerprint, role, item, stage, change, reason, code))
    for fingerprint, role, item, stage, change, reason, code in sorted(pending, key=lambda p: p[0]):
        assert source is not None and source.subject_version is not None
        inserted = conn.execute(
            insert(t.agent_proposal)
            .values(
                id=uuid.uuid4().hex,
                project_id=request.project_id,
                role=role,
                item=item,
                stage_id=stage,
                change=change,
                reason=reason,
                subject_version=source.subject_version,
                fingerprint=fingerprint,
                state="rejected"
                if code
                else "stale"
                if active_version is not None and source.subject_version != active_version
                else "open",
                reject_code=code,
            )
            .on_conflict_do_nothing(index_elements=["project_id", "fingerprint"])
            .returning(t.agent_proposal.c.id)
        ).scalar_one_or_none()
        row = conn.execute(
            select(t.agent_proposal)
            .where(
                t.agent_proposal.c.project_id == request.project_id,
                t.agent_proposal.c.fingerprint == fingerprint,
            )
            .with_for_update()
        ).one()
        added = conn.execute(
            insert(t.agent_proposal_evidence)
            .values(
                proposal_id=row.id,
                project_id=request.project_id,
                kind="learn",
                source_id=artifact_id,
                source_digest=source.sha256,
            )
            .on_conflict_do_nothing()
            .returning(t.agent_proposal_evidence.c.source_id)
        ).scalar_one_or_none()
        if inserted is None and (
            added is not None or (row.state == "stale" and source.subject_version == active_version)
        ):
            values: dict[str, Any] = {"revision": row.revision + 1, "updated_at": func.now()}
            if row.state == "stale" and source.subject_version == active_version and code is None:
                values.update(state="open", subject_version=source.subject_version)
            conn.execute(update(t.agent_proposal).where(t.agent_proposal.c.id == row.id).values(**values))
        counts["agentRepeated" if inserted is None else "agentRejected" if code else "agentProposed"] += 1
    return counts


def evidence_query(evidence: Any = t.agent_proposal_evidence):
    """Nguồn Learn, thống kê hoặc câu Ask còn thuộc phạm vi đã ghi."""
    artifact, run, attempt = t.artifact, t.stage_run, t.attempt
    question, conversation = t.ask_question, t.ask_conversation
    ask_project = (
        select(t.ask_question_project.c.question_id)
        .where(
            t.ask_question_project.c.question_id == question.c.id,
            t.ask_question_project.c.project_id == evidence.c.project_id,
        )
        .correlate(question, evidence)
        .exists()
        | select(t.ask_source.c.question_id)
        .where(
            t.ask_source.c.question_id == question.c.id, t.ask_source.c.project_id == evidence.c.project_id
        )
        .correlate(question, evidence)
        .exists()
    )
    return (
        select(
            evidence,
            case(
                (evidence.c.kind == "learn", artifact.c.created_at),
                (evidence.c.kind == "ask", question.c.ended_at),
                else_=attempt.c.ended_at,
            ).label("time"),
        )
        .outerjoin(
            artifact,
            (evidence.c.kind == "learn")
            & (artifact.c.project_id == evidence.c.project_id)
            & (artifact.c.id == evidence.c.source_id)
            & (artifact.c.sha256 == evidence.c.source_digest),
        )
        .outerjoin(run, (run.c.project_id == artifact.c.project_id) & (run.c.id == artifact.c.stage_run_id))
        .outerjoin(
            attempt,
            (evidence.c.kind == "statistics")
            & (attempt.c.project_id == evidence.c.project_id)
            & (attempt.c.id == evidence.c.source_id)
            & (attempt.c.subject_version == evidence.c.source_digest),
        )
        .outerjoin(question, (evidence.c.kind == "ask") & (question.c.id == evidence.c.source_id))
        .outerjoin(conversation, conversation.c.id == question.c.conversation_id)
        .where(
            (
                (evidence.c.kind == "learn")
                & (artifact.c.kind == "lessons")
                & artifact.c.content.is_not(None)
                & (run.c.status == "succeeded")
                & run.c.reason.is_distinct_from("superseded")
            )
            | (
                (evidence.c.kind == "statistics")
                & (attempt.c.executor == "real")
                & attempt.c.ended_at.is_not(None)
                & attempt.c.outcome.in_(("passed", "failed"))
            )
            | (
                (evidence.c.kind == "ask")
                & (question.c.state == "done")
                & (conversation.c.expires_at > func.now())
                & ask_project
            )
        )
    )


def evidence_state(row: Any, count: int) -> str:
    if (
        row.state == "dismissed"
        and row.dismissed_evidence_count is not None
        and count > row.dismissed_evidence_count
    ):
        return "open"
    return row.state


def suggestion_changes(row: Any, loaded: Any) -> tuple[str, Changes]:
    stage_id = row.stage_id or next(
        (k for k, s in loaded.registry.stages.items() if s.kind == "llm" and s.role == row.role), None
    )
    if stage_id is None or stage_id not in loaded.config.prompts:
        raise ValueError
    if loaded.registry.stages[stage_id].role != row.role:
        raise ValueError
    if row.item == "prompt":
        data = {"prompts": {stage_id: loaded.config.prompts[stage_id].rstrip() + "\n\n" + row.change["text"]}}
    elif row.item == "skills":
        skill, action = row.change["skill"], row.change["action"]
        if action not in ("add", "remove") or not any(
            s.id == skill and s.available for s in loaded.config.skills
        ):
            raise ValueError
        enabled = {s.id for s in loaded.config.skills if stage_id in s.stages}
        enabled.add(skill) if action == "add" else enabled.discard(skill)
        data = {"skills": {stage_id: tuple(sorted(enabled))}}
    else:
        field = "minutes" if row.item == "duration" else row.item
        if field not in ("cli_order", "model_tier", "token_limit", "minutes"):
            raise ValueError
        key = row.role if field in ("cli_order", "model_tier") else stage_id
        data = {field: {key: row.change["value"]}}
    return stage_id, Changes.model_validate(data)
