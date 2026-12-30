"""Ghi và đọc kết quả đánh giá, biên nhận. Hàng đã ghi không sửa; ID là digest nội dung."""

import hashlib
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import AwareDatetime
from sqlalchemy import Connection, Row, exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on, insert

from aegisflow.contracts.base import Contract, Id, Sha256, canonical_json
from aegisflow.db import tables as t
from aegisflow.evaluation.benchmark import Scorecard, Verdict
from aegisflow.evaluation.release import Receipt
from aegisflow.evaluation.subject import Subject

IMPORT_LOCK = 70410013
_OTHER_COMMITS = 20

run, receipt = t.evaluation_run, t.evaluation_receipt
_LATEST = (run.c.recorded_at.desc(), run.c.seq.desc())


class StoreError(ValueError):
    pass


class Origin(Contract):
    project_id: Id
    request_id: Id
    attempt_id: Id


class NewRun(Contract):
    case_id: str
    case_version: str
    case_digest: Sha256
    split: Literal["train", "holdout"]
    workflow: str | None
    subject: Subject
    evidence_kind: Literal["contract", "simulated", "live"]
    rubric_version: str | None = None
    scorecard: Scorecard | None = None
    verdict: Verdict
    reason: str | None = None
    origin: Origin | None = None
    recorded_at: AwareDatetime


def _id(value: object) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def import_lock(conn: Connection) -> None:
    """Hai lượt nhập không chen nhau giữa bước kiểm digest và bước ghi."""
    conn.execute(select(func.pg_advisory_xact_lock(IMPORT_LOCK)))


def _check_origin(conn: Connection, item: NewRun) -> None:
    origin = item.origin
    if origin is None:
        return
    row = conn.execute(
        select(t.attempt.c.subject_version).where(
            t.attempt.c.project_id == origin.project_id,
            t.attempt.c.request_id == origin.request_id,
            t.attempt.c.id == origin.attempt_id,
        )
    ).first()
    if row is None:
        raise StoreError("unknown_attempt")
    if row.subject_version is not None and row.subject_version != item.subject.version:
        raise StoreError("subject_mismatch")


def save_run(conn: Connection, item: NewRun) -> bool:
    """True khi có hàng mới. Bên gọi giữ import_lock."""
    changed = select(
        exists().where(
            run.c.case_id == item.case_id,
            run.c.case_version == item.case_version,
            run.c.case_digest != item.case_digest,
        )
    )
    if conn.scalar(changed):
        raise StoreError("case_changed")
    _check_origin(conn, item)
    data = item.model_dump(mode="json")
    created = conn.scalar(
        insert(run)
        .values(
            id=_id(data),
            subject_version=item.subject.version,
            recorded_at=item.recorded_at,
            **(data["origin"] or {}),
            **{key: value for key, value in data.items() if key not in ("origin", "recorded_at")},
        )
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(run.c.id)
    )
    return created is not None


def save_receipt(
    conn: Connection,
    kind: Literal["release", "readiness", "office"],
    payload: dict[str, Any],
    *,
    profile: str | None = None,
    commit: str | None = None,
) -> bool:
    created = conn.scalar(
        insert(receipt)
        .values(
            id=_id([kind, profile, commit, payload]),
            kind=kind,
            profile=profile,
            commit_sha=commit,
            payload=payload,
        )
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(receipt.c.id)
    )
    return created is not None


def latest_runs(
    conn: Connection, *, subject: str | None = None, case: tuple[str, str] | None = None
) -> tuple[Row[Any], ...]:
    """Kết quả mới nhất cho từng (ca, version, loại bằng chứng)."""
    keys = (run.c.case_id, run.c.case_version, run.c.evidence_kind)
    query = select(run).ext(distinct_on(*keys)).order_by(*keys, *_LATEST)
    if subject is not None:
        query = query.where(run.c.subject_version == subject)
    if case is not None:
        query = query.where(run.c.case_id == case[0], run.c.case_version == case[1])
    return tuple(conn.execute(query).all())


def known_subjects(conn: Connection, limit: int = 50) -> tuple[Row[Any], ...]:
    newest = (
        select(run.c.subject_version, run.c.subject, run.c.recorded_at, run.c.seq)
        .ext(distinct_on(run.c.subject_version))
        .order_by(run.c.subject_version, *_LATEST)
        .subquery()
    )
    query = select(newest).order_by(newest.c.recorded_at.desc(), newest.c.seq.desc()).limit(limit)
    return tuple(conn.execute(query).all())


def _receipts(rows: Iterable[Row[Any]]) -> tuple[tuple[str, Receipt], ...]:
    return tuple((row.id, Receipt.model_validate(row.payload)) for row in rows)


def release_receipts(conn: Connection, commit: str | None) -> tuple[tuple[str, Receipt], ...]:
    """Mọi biên nhận của commit này, cùng vài biên nhận commit khác chỉ để nói rõ lý do chưa đạt."""
    base = select(receipt).where(receipt.c.kind == "release")
    recent = base.order_by(receipt.c.seq.desc()).limit(_OTHER_COMMITS)
    if commit is None:
        return _receipts(conn.execute(recent).all())
    same = conn.execute(base.where(receipt.c.commit_sha == commit)).all()
    return _receipts((*same, *conn.execute(recent.where(receipt.c.commit_sha != commit)).all()))


def latest_receipt(
    conn: Connection, kind: Literal["readiness", "office"], *, profile: str | None = None, commit=None
) -> Row[Any] | None:
    query = select(receipt).where(receipt.c.kind == kind)
    if kind == "readiness":
        query = query.where(receipt.c.profile == profile, receipt.c.commit_sha == commit)
    return conn.execute(query.order_by(receipt.c.seq.desc()).limit(1)).first()
