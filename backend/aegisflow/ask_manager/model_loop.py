"""Trả lời một câu đã claim; chỉ gửi sau giữ chỗ và kiểm nguồn."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from threading import Event
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import (
    access,
    catalogue,
    instructions,
    jobs,
    ledger,
    output,
    payload,
    provider,
    reports,
    reuse,
)
from aegisflow.ask_manager.library import Piece
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import ToolResult
from aegisflow.context.compiler import estimate
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.usage.funds import Refused

_REASONS = frozenset(
    "no_account needs_signin model_missing model_off quota rate_limited key money "
    "budget_question budget_day budget_system provider_unclear provider_refused "
    "bad_answer too_large source_withdrawn".split()
)
_TOOL_CODES = frozenset("unknown_tool invalid_args not_found unavailable database_error".split())


def _now():
    return None


def _safe(value):
    return payload._data(value, "")


def _unique(sources):
    return tuple(sorted(set(sources)))


def _projects(scope, sources):
    return tuple(
        sorted(
            {s.project_id for s in sources if s.project_id is not None}
            | ({scope.project_id} if scope.project_id is not None else set())
        )
    )


class Answerer:
    def __init__(
        self,
        engine,
        context,
        data_dir,
        defaults,
        budget,
        *,
        call=provider.call,
        clock: Callable[[], datetime | None] = _now,
    ):
        self.engine, self.context, self.data_dir = engine, context, data_dir
        self.defaults, self.budget, self.call, self.clock = defaults, budget, call, clock

    def __call__(self, claimed: jobs.Claimed, still_mine: Callable[[], bool]) -> None:
        if not still_mine():
            return
        with self.engine.begin() as conn:
            if not jobs.renew(conn, claimed, now=self.clock()):
                return
        try:
            with self.engine.connect() as conn:
                question = conn.execute(select(t.ask_question).where(t.ask_question.c.id == claimed.id)).one()
                chat = conn.execute(
                    select(t.ask_conversation).where(t.ask_conversation.c.id == question.conversation_id)
                ).one()
                scope = access.resolve(conn, chat.actor_id, chat.project_id)
                turns = payload.history(conn, scope, chat.id, question.position)
                # Giữ phạm vi bảo thủ của lịch sử, kể cả lượt không có citation.
                history_projects = (
                    tuple(
                        conn.scalars(
                            select(t.ask_question_project.c.project_id)
                            .join(t.ask_question, t.ask_question.c.id == t.ask_question_project.c.question_id)
                            .where(
                                t.ask_question.c.conversation_id == chat.id,
                                t.ask_question.c.position < question.position,
                                t.ask_question.c.state == "done",
                                t.ask_question_project.c.project_id.in_(scope.project_ids),
                            )
                            .distinct()
                        )
                    )
                    if turns
                    else ()
                )
                report = conn.execute(
                    select(t.ask_report, t.request.c.key.label("request_key"))
                    .outerjoin(
                        t.request,
                        (t.request.c.id == t.ask_report.c.request_id)
                        & (t.request.c.project_id == t.ask_report.c.project_id),
                    )
                    .where(t.ask_report.c.question_id == claimed.id)
                ).first()
                previous = conn.execute(
                    select(t.ask_call.c.number, t.ask_call.c.send_state).where(
                        t.ask_call.c.question_id == claimed.id
                    )
                ).all()
        except ApiError:
            return self._finish(claimed, still_mine, reason="source_withdrawn")
        if any(c.send_state != "prepared" for c in previous):
            return self._finish(claimed, still_mine, reason="provider_unclear")
        if question.text != payload._mask(question.text):
            with self.engine.begin() as conn:
                if not still_mine() or not jobs.renew(conn, claimed, now=self.clock()):
                    return
                conn.execute(
                    update(t.ask_question)
                    .where(t.ask_question.c.id == claimed.id)
                    .values(text=payload._mask(question.text))
                )
        context = replace(self.context, scope=scope)
        tier = (
            "strong"
            if question.kind == "draft"
            and chat.screen in ("registry:plan", "registry:implement", "registry:review")
            else "cheap"
        )
        output_tokens = 4000 if question.kind == "draft" else 1500
        results: tuple[ToolResult, ...] = tuple([])  # `()` làm pyright coi là luôn rỗng
        pieces: tuple[Piece, ...] = tuple([])
        used: tuple[output.UsedCall, ...] = ()
        sent_sources: tuple[Source, ...] = ()
        sent_projects = tuple(sorted(set(history_projects) | set(_projects(scope, ()))))
        cached = {}
        notices: list[str] = []

        def run_reading(name, arguments):
            nonlocal results, pieces, used, candidates, projects
            args = {str(_safe(k)): _safe(v) for k, v in arguments.items()}
            key = json.dumps((name, args), sort_keys=True)
            if key in cached:
                return
            outcome = catalogue.run(self.engine, context, name, args, now=self.clock())
            cached[key] = outcome
            if outcome.refused:
                notices.append(
                    "Function refused: "
                    + name
                    + " "
                    + (outcome.refused if outcome.refused in _TOOL_CODES else "unavailable")
                )
            if outcome.result:
                result = ToolResult.model_validate(_safe(outcome.result.model_dump(mode="json")))
                results += (result,)
                used += (
                    output.UsedCall(
                        name=name,
                        args=args,
                        digest=result.digest(),
                        tokens=estimate(payload._json(result.model_dump(mode="json"))),
                    ),
                )
            elif outcome.refused is None:
                batch = tuple(Piece.model_validate(_safe(p.model_dump(mode="json"))) for p in outcome.pieces)
                pieces += batch
                used += (
                    output.UsedCall(
                        name=name,
                        args=args,
                        digest=sha256(
                            json.dumps([p.model_dump(mode="json") for p in batch], sort_keys=True).encode()
                        ).hexdigest(),
                        tokens=estimate(payload._json([p.model_dump(mode="json") for p in batch])),
                    ),
                )
            candidates = _unique(
                (*candidates, *(s for r in results for s in r.sources), *(p.source for p in pieces))
            )
            projects = tuple(sorted(set(projects) | set(_projects(scope, candidates))))

        candidates = _unique(s for turn in turns for s in turn.sources)
        projects = tuple(sorted(set(sent_projects) | set(_projects(scope, candidates))))
        with self.engine.connect() as conn:
            at = self.clock() or conn.scalar(select(func.clock_timestamp()))
            found = reuse.candidate(conn, question, chat, scope, self.defaults, self.budget, at)
        if found is not None and not previous:
            old, old_answer = found
            for item in old_answer.calls:
                if not still_mine():
                    return
                run_reading(item.name, item.args)
            if len(used) == len(old_answer.calls) and all(
                a.digest == b.digest for a, b in zip(used, old_answer.calls, strict=True)
            ):
                with self.engine.connect() as conn:
                    old_sources = tuple(
                        Source(**dict(row._mapping))
                        for row in conn.execute(
                            select(*(t.ask_source.c[k] for k in Source.model_fields)).where(
                                t.ask_source.c.question_id == old.id
                            )
                        )
                    )
                    old_projects = tuple(
                        conn.scalars(
                            select(t.ask_question_project.c.project_id).where(
                                t.ask_question_project.c.question_id == old.id
                            )
                        )
                    )
                if (
                    set(old_answer.sources) <= set(old_sources)
                    and set(old_answer.refs.values()) <= set(old_answer.sources)
                    and all(set(r.sources) <= set(old_sources) for r in old_answer.results)
                    and self._finish(
                        claimed,
                        still_mine,
                        answer=old_answer,
                        scope=scope,
                        sources=old_sources,
                        projects=old_projects,
                        model=old.model,
                        reused_from=old.id,
                        as_of=old.as_of,
                    )
                ):
                    return
            results, pieces, used, cached, notices = (), (), (), {}, []
            candidates = _unique(s for turn in turns for s in turn.sources)
            projects = tuple(sorted(set(sent_projects) | set(_projects(scope, candidates))))
        if report is not None:
            for name, base in reports.PLANS[report.kind]:
                with self.engine.connect() as conn:
                    if not payload.recheck(conn, scope.actor_id, projects, candidates):
                        return self._finish(claimed, still_mine, reason="source_withdrawn")
                args = dict(base)
                if report.kind == "request":
                    args["key"] = report.request_key
                    if name == "get_request":
                        args["project_id"] = report.project_id
                run_reading(name, args)
            if not used:
                return self._finish(claimed, still_mine, reason="source_withdrawn")
        bad = False
        first = max((c.number for c in previous), default=0) + 1
        if first > ledger.CALLS:
            return self._finish(claimed, still_mine, reason="budget_question")
        for number in range(first, ledger.CALLS + 1):
            if not still_mine():
                return
            candidates = _unique(
                (
                    *sent_sources,
                    *(s for turn in turns for s in turn.sources),
                    *(s for r in results for s in r.sources),
                    *(p.source for p in pieces),
                )
            )
            projects = tuple(sorted(set(sent_projects) | set(_projects(scope, candidates))))
            while still_mine():
                with self.engine.connect() as conn:
                    valid = payload.recheck(conn, scope.actor_id, projects, candidates)
                    costs = conn.execute(
                        select(
                            t.ask_call.c.status, t.ask_call.c.reserved_tokens, t.ask_call.c.spent_tokens
                        ).where(t.ask_call.c.question_id == claimed.id)
                    ).all()
                    charged = sum(
                        c.spent_tokens if c.status == "settled" else c.reserved_tokens for c in costs
                    )
                    account = (
                        provider.pick(
                            conn,
                            tier,
                            self.defaults,
                            self.clock() or conn.scalar(select(func.clock_timestamp())),
                            work="report" if report is not None else "ask",
                        )
                        if valid
                        else None
                    )
                    vendor = (
                        conn.scalar(
                            select(t.runtime_account.c.provider).where(t.runtime_account.c.id == account.id)
                        )
                        if account is not None and not isinstance(account, provider.Unavailable)
                        else None
                    )
                if not isinstance(account, provider.Unavailable) or account.code != "busy":
                    break
                with self.engine.begin() as conn:
                    jobs.waiting(conn, claimed, now=self.clock())
                Event().wait(0.25)
            else:
                return
            if not valid:
                return self._finish(claimed, still_mine, reason="source_withdrawn")
            if isinstance(account, provider.Unavailable):
                return self._finish(claimed, still_mine, reason=account.code)
            assert account is not None
            model = account.model
            if not isinstance(vendor, str) or model is None:
                return self._finish(claimed, still_mine, reason="model_missing")
            remaining = ledger.QUESTION_TOKENS - charged
            if remaining <= output_tokens:
                return self._finish(claimed, still_mine, reason="budget_question")
            final = number == ledger.CALLS or report is not None
            system = instructions.TEXT + "\n" + "\n".join(notices)

            def prepare(last, system=system, results=results, pieces=pieces, remaining=remaining):
                return payload.build(
                    system + ("\nNo function may be called any more. Return blocks only." if last else ""),
                    () if last else catalogue.described(scope),
                    turns,
                    question.text,
                    results,
                    pieces,
                    language=question.language,
                    cap_tokens=remaining,
                    output_tokens=output_tokens,
                )

            prepared = prepare(final)
            if (
                isinstance(prepared, payload.Prepared)
                and not final
                and (remaining < 2 * (prepared.input_tokens + output_tokens))
            ):
                final = True
                prepared = prepare(True)
            if isinstance(prepared, payload.TooLarge):
                return self._finish(claimed, still_mine, reason="too_large")
            projects = tuple(sorted(set(sent_projects) | set(_projects(scope, prepared.sources))))
            with self.engine.begin() as conn:
                valid = payload.recheck(conn, scope.actor_id, projects, candidates)
                held = (
                    ledger.hold(
                        conn,
                        call_id=uuid4().hex,
                        question_id=claimed.id,
                        actor_id=scope.actor_id,
                        number=number,
                        generation=claimed.generation,
                        account_id=account.id,
                        provider=vendor,
                        model=model,
                        tier=tier,
                        tokens=prepared.input_tokens + output_tokens,
                        seconds=claimed.seconds,
                        project_ids=projects,
                        sources=prepared.sources,
                        defaults=self.budget,
                        now=self.clock(),
                    )
                    if valid and still_mine()
                    else None
                )
            if not valid:
                return self._finish(claimed, still_mine, reason="source_withdrawn")
            if held is None:
                return
            if isinstance(held, Refused):
                reason = {
                    "ask_question": "budget_question",
                    "calls": "budget_question",
                    "ask_day": "budget_day",
                    "day_end": "budget_day",
                }.get(held.scope, "budget_system")
                return self._finish(claimed, still_mine, reason=reason)
            with self.engine.connect() as conn:
                valid = payload.recheck(conn, scope.actor_id, projects, candidates)
            if not valid:
                return self._finish(claimed, still_mine, reason="source_withdrawn")
            if not still_mine() or not jobs.begin_send(self.engine, claimed, held.id, now=self.clock()):
                return
            sent_sources = _unique((*sent_sources, *prepared.sources))
            sent_projects = projects
            if not still_mine():
                return
            while still_mine():
                with self.engine.connect() as conn:
                    valid = payload.recheck(conn, scope.actor_id, projects, candidates)
                if not valid:
                    return self._finish(claimed, still_mine, reason="source_withdrawn")
                response = self.call(
                    self.engine,
                    self.data_dir,
                    account,
                    prepared.messages,
                    output_tokens=output_tokens,
                    call_id=held.id,
                    still_mine=still_mine,
                    now=self.clock() or datetime.now(UTC),
                )
                if not isinstance(response, provider.NotSent) or response.code != "busy":
                    break
                with self.engine.begin() as conn:
                    jobs.waiting(conn, claimed, now=self.clock())
                Event().wait(0.25)
            else:
                return
            if not still_mine():
                return
            with self.engine.begin() as conn:
                if isinstance(response, provider.Answered):
                    ledger.settle(conn, held.id, response.usage, now=self.clock())
                elif isinstance(response, provider.Refused):
                    ledger.settle(
                        conn,
                        held.id,
                        UsageRecord(
                            provider=vendor,
                            adapter_namespace="ask_manager",
                            adapter_call_key=held.id,
                            input_total=0,
                            output_total=0,
                        ),
                        now=self.clock(),
                    )
                elif isinstance(response, provider.NotSent):
                    # Provider xác nhận chưa gửi: hoàn lại trạng thái để release trong cùng giao dịch.
                    ledger._locked(conn, held.id)
                    conn.execute(
                        update(t.ask_call)
                        .where(t.ask_call.c.id == held.id, t.ask_call.c.send_state == "sent")
                        .values(send_state="prepared", sent_at=None)
                    )
                    ledger.release(conn, held.id, now=self.clock())
                else:
                    ledger.mark_unknown(conn, held.id, now=self.clock())
            if not isinstance(response, provider.Answered):
                reason = (
                    "provider_unclear"
                    if isinstance(response, provider.Unknown)
                    else (response.code if response.code in _REASONS else "provider_refused")
                )
                return self._finish(claimed, still_mine, reason=reason)
            text = response.text if not response.truncated and not response.problem else ""
            readings, raw = instructions.readings(text), output.parse(text)
            if readings is not None and not final:
                for reading in readings.call:
                    if not still_mine():
                        return
                    with self.engine.connect() as conn:
                        valid = payload.recheck(conn, scope.actor_id, projects, candidates)
                    if not valid:
                        return self._finish(claimed, still_mine, reason="source_withdrawn")
                    run_reading(reading.name, reading.args)
                continue
            if raw is None:
                if bad or (final and report is None) or (readings is not None and report is None):
                    return self._finish(claimed, still_mine, reason="bad_answer")
                bad = True
                notices.append("The answer was not valid. Try once more with valid JSON blocks.")
                continue
            clean = output.clean(raw, prepared.refs, results, allow_draft=question.kind == "draft")
            if report is not None:
                tables = tuple(
                    output.Table(
                        kind="table", result=i, title=reports.TITLES[r.name][question.language == "vi"]
                    )
                    for i, r in enumerate(results)
                    if r.rows
                )
                blocks = tuple(b for b in clean.blocks if isinstance(b, (output.Finding, output.Open)))
                clean = clean.model_copy(
                    update={"blocks": tables + blocks, "no_source": clean.no_source and not tables}
                )
            answer_sources = _unique((*sent_sources, *clean.sources))
            answer_projects = tuple(sorted(set(sent_projects) | set(_projects(scope, answer_sources))))
            answer = output.stored(
                clean.model_copy(update={"sources": answer_sources}), results, used, prepared.refs
            )
            answer = answer.model_copy(update={"prompt": reuse.prompt_digest(scope)})
            self._finish(
                claimed,
                still_mine,
                answer=answer,
                scope=scope,
                sources=answer_sources,
                projects=answer_projects,
                model=model,
            )
            return

    def _finish(
        self,
        claimed,
        still_mine,
        *,
        reason=None,
        answer=None,
        scope=None,
        sources=(),
        projects=(),
        model=None,
        reused_from=None,
        as_of=None,
    ) -> Any:
        if not still_mine():
            return
        with self.engine.begin() as conn:
            if (
                reused_from is not None
                and conn.execute(
                    select(t.ask_question.c.id)
                    .where(t.ask_question.c.id == reused_from, t.ask_question.c.state == "done")
                    .with_for_update()
                ).first()
                is None
            ):
                return False
            if answer is not None:
                assert scope is not None
                if not payload.recheck(conn, scope.actor_id, projects, sources):
                    if reused_from is not None:
                        return False
                    answer, reason = None, "source_withdrawn"
            if not still_mine():
                return
            if not jobs.finish(
                conn,
                claimed,
                answer=answer.model_dump(mode="json") if answer else None,
                reason=reason,
                now=self.clock(),
            ):
                return
            if answer is None:
                conn.execute(
                    update(t.ask_question).where(t.ask_question.c.id == claimed.id).values(reused_from=None)
                )
            if answer is not None:
                if sources:
                    conn.execute(
                        insert(t.ask_source),
                        [dict(question_id=claimed.id, **s.model_dump()) for s in sources],
                    )
                if projects:
                    conn.execute(
                        pg_insert(
                            t.ask_question_project
                        ).on_conflict_do_nothing(),  # project đã chọn có sẵn từ lúc hỏi
                        [dict(question_id=claimed.id, project_id=p) for p in projects],
                    )
                conn.execute(
                    update(t.ask_question)
                    .where(t.ask_question.c.id == claimed.id)
                    .values(
                        model=model,
                        as_of=as_of or self.clock() or func.clock_timestamp(),
                        reused_from=reused_from,
                    )
                )
            return True
