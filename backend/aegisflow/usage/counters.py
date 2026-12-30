from typing import Literal

from aegisflow.contracts.base import Contract, Counter, Flag, Id


class CounterSample(Contract):
    call_key: Id
    branch: Id
    source_event_id: Id
    mode: Literal["delta", "cumulative", "final"]
    tokens: Counter
    reset: Flag = False


class Cursor(Contract):
    call_key: Id
    branch: Id
    watermark: Counter
    counted: Counter
    seen_event_ids: tuple[Id, ...]
    last_event_id: Id


class LedgerDelta(Contract):
    tokens: int
    status: Literal["applied", "duplicate", "needs_review"]
    correction_of: Id | None = None


def apply_sample(cursor: Cursor | None, sample: CounterSample) -> tuple[Cursor, LedgerDelta]:
    if cursor is not None:
        if cursor.call_key != sample.call_key:
            raise ValueError("call identity differs")
        if sample.source_event_id in cursor.seen_event_ids:
            return cursor, LedgerDelta(tokens=0, status="duplicate")
        if (sample.branch != cursor.branch and not sample.reset) or (
            sample.mode == "cumulative" and sample.tokens < cursor.watermark and not sample.reset
        ):
            return cursor, LedgerDelta(tokens=0, status="needs_review")
    watermark = 0 if cursor is None or sample.reset else cursor.watermark
    counted = 0 if cursor is None else cursor.counted
    if sample.mode == "delta":
        delta = sample.tokens
        watermark += sample.tokens
    else:  # so với mốc của nhánh, không với tổng: phần trước lần đặt lại vẫn là token đã dùng
        delta = sample.tokens - watermark
        watermark = sample.tokens
    correction = cursor.last_event_id if delta < 0 and cursor is not None else None
    return Cursor(
        call_key=sample.call_key,
        branch=sample.branch,
        watermark=watermark,
        counted=counted + delta,
        seen_event_ids=(*cursor.seen_event_ids, sample.source_event_id)
        if cursor
        else (sample.source_event_id,),
        last_event_id=sample.source_event_id,
    ), LedgerDelta(tokens=delta, status="applied", correction_of=correction)
