"""Đọc ca đánh giá, kết quả, và so sánh. Ca holdout chỉ có ID, version, kết quả."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Row, String, cast, select

from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer, store
from aegisflow.evaluation.benchmark import Scorecard, compare_versions
from aegisflow.evaluation.cases import CaseError, CaseSet, load_cases, public_view

router = APIRouter(prefix="/api/v1/evaluations")
Version = Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")]
Verdict = Literal["blocked", "failed", "incomplete", "passed"]


class Measure(View):
    state: Literal["measured", "not_measured"]
    value: float | None


class StageResult(View):
    stage: str
    verdict: Verdict
    blockingFacts: tuple[str, ...]
    lower: float
    upper: float


class ResultView(View):
    subjectVersion: str
    caseDigest: str
    verdict: Verdict
    blockingFacts: tuple[str, ...]
    lower: Measure
    upper: Measure
    tokens: Measure
    recordedAt: datetime


class ResultsByKind(View):
    """Ba loại bằng chứng đứng riêng, không có số gộp."""

    contract: ResultView | None
    simulated: ResultView | None
    live: ResultView | None


class CaseView(View):
    id: str
    version: str
    split: Literal["train", "holdout"]
    digest: str
    evidenceKind: str
    stage: str | None
    workflow: str | None
    category: str | None
    description: str | None
    results: ResultsByKind


class CaseList(View):
    cases: tuple[CaseView, ...]


class HistoryItem(View):
    evidenceKind: Literal["contract", "simulated", "live"]
    result: ResultView
    stages: tuple[StageResult, ...]


class CaseDetail(View):
    case: CaseView
    history: tuple[HistoryItem, ...]
    nextCursor: str | None


class ComparedCase(View):
    id: str
    version: str
    split: Literal["train", "holdout"]
    left: ResultView | None
    right: ResultView | None
    tokenDifference: Measure
    exclusionReasons: tuple[str, ...]
    better: bool


class ComparisonView(View):
    left: str
    right: str
    contract: tuple[ComparedCase, ...]
    simulated: tuple[ComparedCase, ...]
    live: tuple[ComparedCase, ...]


def reader(actor: Annotated[Actor, Depends(require_actor)]) -> Actor:
    if actor.kind not in ("owner", "manager"):
        raise missing()
    return actor


Reader = Annotated[Actor, Depends(reader)]


def measure(value: Any) -> Measure:
    return Measure(
        state="not_measured" if value is None else "measured", value=None if value is None else float(value)
    )


def corpus(http: Request) -> CaseSet:
    try:
        return load_cases(http.app.state.evals_root)
    except (CaseError, OSError):
        raise ApiError(503, "cases_unavailable", "Evaluation cases are unavailable") from None


def _card(row: Row[Any]) -> Scorecard | None:
    return Scorecard.model_validate(row.scorecard) if row.scorecard is not None else None


def _open_card(row: Row[Any]) -> Scorecard | None:
    """Điểm, token và lý do chặn của ca holdout là đáp án: API chỉ đưa kết luận."""
    return None if row.split == "holdout" else _card(row)


def _result(row: Row[Any]) -> ResultView:
    card = _open_card(row)
    return ResultView(
        subjectVersion=row.subject_version,
        caseDigest=row.case_digest,
        verdict=row.verdict,
        blockingFacts=card.blocking_facts if card else (),
        lower=measure(card.lower if card else None),
        upper=measure(card.upper if card else None),
        tokens=measure(card.tokens if card else None),
        recordedAt=row.recorded_at,
    )


def _by_kind(rows: list[Row[Any]]) -> ResultsByKind:
    found = {row.evidence_kind: _result(row) for row in rows}
    return ResultsByKind(
        contract=found.get("contract"), simulated=found.get("simulated"), live=found.get("live")
    )


def _case(view: dict[str, str | None], rows: list[Row[Any]]) -> CaseView:
    return CaseView.model_validate(
        dict(
            id=view["id"],
            version=view["version"],
            split=view["split"],
            digest=view["digest"],
            evidenceKind=view["evidence_kind"],
            results=_by_kind(rows),
            **{key: view.get(key) for key in ("stage", "workflow", "category", "description")},
        )
    )


@router.get("/cases", response_model=CaseList)
def cases(http: Request, actor: Reader) -> CaseList:
    loaded = corpus(http)
    rows: dict[tuple[str, str], list[Row[Any]]] = {}
    with http.app.state.engine.connect() as conn:
        for row in store.latest_runs(conn):
            rows.setdefault((row.case_id, row.case_version), []).append(row)
    views = [public_view(item) for item in loaded.cases]
    return CaseList(cases=tuple(_case(v, rows.get((str(v["id"]), str(v["version"])), [])) for v in views))


@router.get("/cases/{case_id}/{version}", response_model=CaseDetail)
def case_detail(
    case_id: str,
    version: str,
    http: Request,
    actor: Reader,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CaseDetail:
    found = next((c for c in corpus(http).cases if (c.case.id, c.case.version) == (case_id, version)), None)
    if found is None:
        raise missing()
    run = t.evaluation_run
    query = select(run, cast(run.c.seq, String).label("cursor_id")).where(
        run.c.case_id == case_id, run.c.case_version == version
    )
    with http.app.state.engine.connect() as conn:
        latest = store.latest_runs(conn, case=(case_id, version))
        rows, following = page(
            conn,
            query,
            run.c.recorded_at,
            query.selected_columns.cursor_id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
    history = []
    for row in rows:
        card = _open_card(row)
        history.append(
            HistoryItem(
                evidenceKind=row.evidence_kind,
                result=_result(row),
                stages=tuple(
                    StageResult(
                        stage=item.stage,
                        verdict=item.verdict,
                        blockingFacts=item.blocking_facts,
                        lower=float(item.lower),
                        upper=float(item.upper),
                    )
                    for item in (card.stages if card else ())
                ),
            )
        )
    return CaseDetail(
        case=_case(public_view(found), list(latest)), history=tuple(history), nextCursor=following
    )


def _compared(key: tuple[str, str], left: Row[Any] | None, right: Row[Any] | None) -> ComparedCase:
    hidden = any(row is not None and row.split == "holdout" for row in (left, right))
    cards = [_card(row) if row is not None else None for row in (left, right)]
    reasons = [
        f"{side}:{'missing' if row is None else 'no_scorecard'}"
        for side, row, card in zip(("left", "right"), (left, right), cards, strict=True)
        if card is None
    ]
    result = compare_versions(cards[0], cards[1]) if cards[0] and cards[1] else None
    if hidden:
        result, reasons = None, []
    return ComparedCase(
        id=key[0],
        version=key[1],
        split="holdout" if hidden else "train",
        left=_result(left) if left is not None else None,
        right=_result(right) if right is not None else None,
        tokenDifference=measure(result.token_difference if result else None),
        exclusionReasons=result.exclusion_reasons if result else tuple(reasons),
        better=result.better if result else False,
    )


@router.get("/compare", response_model=ComparisonView)
def compare(left: Version, right: Version, http: Request, actor: Reader) -> ComparisonView:
    installed = http.app.state.subject
    sides = []
    with http.app.state.engine.connect() as conn:
        for version in (left, right):
            rows = store.latest_runs(conn, subject=version)
            known = rows or pointer.last_active(conn, version) or (installed and installed.version == version)
            if not known:
                raise missing()
            sides.append({(r.evidence_kind, r.case_id, r.case_version): r for r in rows})
    groups: dict[str, list[ComparedCase]] = {"contract": [], "simulated": [], "live": []}
    for key in sorted(sides[0].keys() | sides[1].keys()):
        groups[key[0]].append(_compared((key[1], key[2]), sides[0].get(key), sides[1].get(key)))
    return ComparisonView(
        left=left,
        right=right,
        **{name: tuple(items) for name, items in groups.items()},  # type: ignore[arg-type]
    )
