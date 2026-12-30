"""Tính số đo Ask Manager bằng một truy vấn tổng hợp."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, text

from aegisflow.contracts.base import Contract

KINDS = ("chat", "explain", "draft", "report", "quick")


class Share(Contract):
    numerator: int
    denominator: int


class KindMetrics(Contract):
    kind: str
    questions: int
    without_model_call: Share
    reused: Share
    known_tokens: int
    unknown_tokens: int
    median_tokens: int | None


class LibraryMetrics(Contract):
    answers: int
    estimated_tokens: int


class Metrics(Contract):
    by_kind: tuple[KindMetrics, ...]
    total: KindMetrics
    library: LibraryMetrics


def metric(numerator: int, denominator: int) -> Share:
    return Share(numerator=numerator, denominator=denominator)


_QUERY = text(
    """
    WITH base AS (
        SELECT q.id, q.kind, q.reused_from, q.answer
        FROM ask_question AS q
        JOIN ask_conversation AS c ON c.id = q.conversation_id
        WHERE c.actor_id = :actor_id
          AND q.state = 'done'
          AND q.created_at >= :since
          AND q.created_at < :until
    ), call_stats AS (
        SELECT question_id,
               count(*) AS model_calls,
               count(*) FILTER (WHERE status <> 'settled') AS unknown_calls,
               coalesce(sum(spent_tokens) FILTER (WHERE status = 'settled'), 0) AS known_tokens
        FROM ask_call
        WHERE send_state <> 'prepared' AND question_id IN (SELECT id FROM base)
        GROUP BY question_id
    ), library_stats AS (
        SELECT b.id,
               CASE WHEN count(*) FILTER (WHERE item->>'name' = 'search_library') > 0 THEN 1 ELSE 0 END
                   AS library_answers,
               coalesce(sum((item->>'tokens')::bigint) FILTER (WHERE item->>'name' = 'search_library'), 0)
                   AS estimated_tokens
        FROM base AS b
        LEFT JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(b.answer->'calls') = 'array' THEN b.answer->'calls' ELSE '[]'::jsonb END
        ) AS calls(item) ON true
        GROUP BY b.id
    ), grouped AS (
        SELECT CASE WHEN grouping(b.kind) = 1 THEN 'total' ELSE b.kind END AS kind,
               count(*) AS questions,
               count(*) FILTER (WHERE coalesce(cs.model_calls, 0) = 0) AS no_model,
               count(*) FILTER (WHERE b.reused_from IS NOT NULL) AS reused,
               coalesce(sum(cs.known_tokens), 0) AS known_tokens,
               count(*) FILTER (WHERE coalesce(cs.unknown_calls, 0) > 0) AS unknown_tokens,
               percentile_disc(0.5) WITHIN GROUP (ORDER BY cs.known_tokens)
                   FILTER (WHERE cs.model_calls > 0 AND cs.unknown_calls = 0) AS median_tokens,
               coalesce(sum(ls.library_answers), 0) AS library_answers,
               coalesce(sum(ls.estimated_tokens), 0) AS library_tokens
        FROM base AS b
        LEFT JOIN call_stats AS cs ON cs.question_id = b.id
        JOIN library_stats AS ls ON ls.id = b.id
        GROUP BY GROUPING SETS ((b.kind), ())
    )
    SELECT kind, questions, no_model, reused, known_tokens, unknown_tokens, median_tokens,
           library_answers, library_tokens
    FROM grouped
    ORDER BY CASE WHEN kind = 'total' THEN 1 ELSE 0 END, kind
    """
)


def metrics(conn: Connection, actor_id: str, *, days: int = 30, now: datetime | None = None) -> Metrics:
    if not 1 <= days <= 30:
        raise ValueError("days must be between 1 and 30")
    until = now or datetime.now(UTC)
    rows = conn.execute(
        _QUERY, {"actor_id": actor_id, "since": until - timedelta(days=days), "until": until}
    ).all()
    found = {row.kind: row for row in rows}

    def build(kind: str) -> KindMetrics:
        row = found.get(kind)
        count = int(row.questions) if row else 0
        return KindMetrics(
            kind=kind,
            questions=count,
            without_model_call=metric(int(row.no_model), count) if row else metric(0, 0),
            reused=metric(int(row.reused), count) if row else metric(0, 0),
            known_tokens=int(row.known_tokens) if row else 0,
            unknown_tokens=int(row.unknown_tokens) if row else 0,
            median_tokens=int(row.median_tokens) if row and row.median_tokens is not None else None,
        )

    total = build("total")
    row = found.get("total")
    return Metrics(
        by_kind=tuple(build(kind) for kind in KINDS),
        total=total,
        library=LibraryMetrics(
            answers=int(row.library_answers) if row else 0,
            estimated_tokens=int(row.library_tokens) if row else 0,
        ),
    )
