"""Vòng hỏi có quyền thuê; không gọi model trong giao dịch.

Khóa: _prepare lấy quỹ → request → case; lock_funds chỉ khóa policy và quỹ,
không khóa hàng project/request. _finish lấy request → task → run → attempt → case.
Controls giữ khóa request trước case.
_claim, _queue, _send, renew chỉ khóa case; không lấy khóa request sau case.
Tất toán quỹ dùng giao dịch riêng, không giữ khóa request/case.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import Engine, and_, func, insert, literal, or_, select, true, update

from aegisflow.api.blobs import BlobStore
from aegisflow.ask_manager import provider
from aegisflow.context.projection import mask_secrets
from aegisflow.db import tables as t
from aegisflow.manager import decide as decisions
from aegisflow.manager import evidence
from aegisflow.manager.carry_out import _refuse_execution, carry_out, lock_work
from aegisflow.manager.diagnose import diagnose
from aegisflow.manager.ticket import Ticket, parse_ticket
from aegisflow.orchestration.attempts import unconfirmed_runtime
from aegisflow.orchestration.registry import Registry
from aegisflow.usage import reserve as money
from aegisflow.usage.funds import CallScope, Refused, lock_funds
from aegisflow.usage.policy import BudgetPolicy

log = logging.getLogger(__name__)
TTL = timedelta(seconds=45)
TIMEOUT = timedelta(minutes=15)
_BUDGET = BudgetPolicy()


def _masked_ticket(ticket):
    if ticket.guidance is not None:
        ticket = ticket.model_copy(
            update={"guidance": mask_secrets(ticket.guidance.encode()).decode("utf-8")[:1500]}
        )
    return Ticket.model_validate_json(mask_secrets(ticket.model_dump_json().encode()))


class Halt(Exception):
    def __init__(self, code):
        self.code = code


class CaseCycle:
    def __init__(
        self,
        engine: Engine,
        worker_id: str,
        registry: Registry,
        store: BlobStore,
        *,
        budget: BudgetPolicy = _BUDGET,
        defaults=None,
        pick=provider.pick,
        call=provider.call,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        code_map_install: str | None = None,
        code_map_query=None,
    ):
        self.engine = engine
        self.worker_id = worker_id
        self.registry = registry
        self.store = store
        self.budget = budget
        self.defaults = defaults or {}
        self.pick = pick
        self.call = call
        self.clock = clock
        self.reserve_tokens = 16000
        self.code_map_install = code_map_install
        self.code_map_query = code_map_query

    def _key(self, case):
        return (t.manager_case.c.project_id == case.project_id, t.manager_case.c.id == case.id)

    def _owner(self, case):
        return (
            *self._key(case),
            t.manager_case.c.state == "asking",
            t.manager_case.c.claim_owner == self.worker_id,
            t.manager_case.c.revision == case.revision,
        )

    def _valid(self, conn, case):
        return (
            conn.scalar(
                select(t.manager_case.c.id).where(
                    *self._owner(case),
                    t.manager_case.c.claim_expires_at > self.clock(),
                    func.greatest(t.manager_case.c.created_at, t.request.c.updated_at)
                    > self.clock() - TIMEOUT,
                    t.request.c.updated_at == case.request_updated_at,
                    t.request.c.project_id == t.manager_case.c.project_id,
                    t.request.c.id == t.manager_case.c.request_id,
                    t.request.c.status == "blocked",
                    t.request.c.blocked_reason == "manager_fixing",
                )
            )
            is not None
        )

    def _claim(self):
        at = self.clock()
        with self.engine.begin() as conn:
            row = conn.execute(
                select(t.manager_case)
                .join(
                    t.request,
                    and_(
                        t.request.c.project_id == t.manager_case.c.project_id,
                        t.request.c.id == t.manager_case.c.request_id,
                    ),
                )
                .where(
                    t.request.c.status != "paused",
                    or_(
                        func.greatest(t.manager_case.c.created_at, t.request.c.updated_at) <= at - TIMEOUT,
                        ~select(t.runtime_attempt.c.attempt_id)
                        .join(
                            t.attempt,
                            and_(
                                t.attempt.c.project_id == t.runtime_attempt.c.project_id,
                                t.attempt.c.id == t.runtime_attempt.c.attempt_id,
                            ),
                        )
                        .where(
                            t.attempt.c.project_id == t.request.c.project_id,
                            t.attempt.c.request_id == t.request.c.id,
                            or_(
                                t.runtime_attempt.c.closed_at.is_(None),
                                t.runtime_attempt.c.extinction.is_distinct_from("confirmed"),
                            ),
                        )
                        .exists(),
                    ),
                    or_(
                        and_(
                            t.manager_case.c.state == "queued",
                            or_(
                                t.manager_case.c.claim_expires_at.is_(None),
                                t.manager_case.c.claim_expires_at <= at,
                                func.greatest(t.manager_case.c.created_at, t.request.c.updated_at)
                                <= at - TIMEOUT,
                            ),
                        ),
                        and_(t.manager_case.c.state == "asking", t.manager_case.c.claim_expires_at <= at),
                    ),
                )
                .order_by(t.manager_case.c.created_at, t.manager_case.c.project_id, t.manager_case.c.id)
                .with_for_update(skip_locked=True, of=t.manager_case)
                .limit(1)
            ).first()
            if row is None:
                return None
            conn.execute(
                update(t.manager_case)
                .where(*self._key(row))
                .values(
                    state="asking",
                    claim_owner=self.worker_id,
                    claim_expires_at=at + TTL,
                    revision=row.revision + 1,
                )
                .returning(t.manager_case)
            ).one()
            return conn.execute(
                select(
                    t.manager_case,
                    t.request.c.updated_at.label("request_updated_at"),
                    literal(row.state == "queued" and row.claim_expires_at is not None).label("was_busy"),
                )
                .join(
                    t.request,
                    and_(
                        t.request.c.project_id == t.manager_case.c.project_id,
                        t.request.c.id == t.manager_case.c.request_id,
                    ),
                )
                .where(*self._key(row))
            ).one()

    def _reconcile(self, case, call_ids=None):
        with self.engine.connect() as conn:
            calls = conn.execute(
                select(t.manager_call).where(
                    t.manager_call.c.project_id == case.project_id,
                    t.manager_call.c.case_id == case.id,
                    t.manager_call.c.state.in_(("prepared", "sent")),
                    t.manager_call.c.id.in_(call_ids) if call_ids is not None else true(),
                )
            ).all()
        for call in calls:
            with self.engine.begin() as conn:
                if call.state == "prepared":
                    money.release(conn, case.project_id, call.id, now=self.clock(), defaults=self.budget)
                else:
                    money.mark_unknown(conn, case.project_id, call.id, now=self.clock())
                conn.execute(
                    update(t.manager_call)
                    .where(
                        t.manager_call.c.project_id == case.project_id,
                        t.manager_call.c.id == call.id,
                        t.manager_call.c.state == call.state,
                    )
                    .values(state="not_sent" if call.state == "prepared" else "unknown")
                )

    def _finish(self, case, code=None, ticket=None, *, fallback_code=None, proposal=None):
        """Khóa request → task → run → attempt → case; pause trả lại hàng chờ."""
        if ticket is not None:
            ticket = _masked_ticket(ticket)
        with self.engine.begin() as conn:
            request = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == case.project_id, t.request.c.id == case.request_id)
                .with_for_update()
            ).one()
            lock_work(conn, request)
            row = conn.execute(select(t.manager_case).where(*self._owner(case)).with_for_update()).first()
            if row is None:
                return
            current = request.status == "blocked" and request.blocked_reason == "manager_fixing"
            if request.status == "paused" or (current and request.updated_at != case.request_updated_at):
                conn.execute(
                    update(t.manager_case)
                    .where(*self._owner(case))
                    .values(
                        state="queued", claim_owner=None, claim_expires_at=None, revision=row.revision + 1
                    )
                )
                return
            if row.claim_expires_at <= self.clock():
                return
            if unconfirmed_runtime(conn, case.project_id, case.request_id):
                if max(row.created_at, request.updated_at) > self.clock() - TIMEOUT:
                    conn.execute(
                        update(t.manager_case)
                        .where(*self._owner(case))
                        .values(
                            state="queued", claim_owner=None, claim_expires_at=None, revision=row.revision + 1
                        )
                    )
                    return
                ticket, code = None, "reconciliation_required"
            elif not current:
                ticket, code = None, "request_changed"
            elif max(row.created_at, request.updated_at) <= self.clock() - TIMEOUT:
                ticket, code = None, "busy" if case.was_busy else "timeout"
            elif code == "busy":
                # Hàng queued giữ cặp claim làm mốc chờ; quyền thuê chỉ có khi asking.
                conn.execute(
                    update(t.manager_case)
                    .where(*self._owner(case))
                    .values(
                        state="queued",
                        claim_owner=self.worker_id,
                        claim_expires_at=self.clock() + timedelta(seconds=15),
                        revision=row.revision + 1,
                    )
                )
                return
            decision = None
            if ticket is not None:
                facts = decisions.collect(conn, row, request, self.registry, self.clock())
                decision = decisions.record(
                    conn, row, ticket, facts, self.clock(), fallback_code=fallback_code
                )
                if (
                    isinstance(decision, decisions.Refused)
                    and decision.code == "invalid_target"
                    and ticket.action == "back_to_task"
                ):
                    fallback_code = decision.code
                    ticket = decisions.owner_ticket(fallback_code)
                    decision = decisions.record(
                        conn, row, ticket, facts, self.clock(), fallback_code=fallback_code
                    )
                if isinstance(decision, decisions.Refused):
                    conn.execute(update(t.manager_case).where(*self._owner(case)).values(ticket=None))
                    return decision
            conn.execute(
                update(t.manager_case)
                .where(*self._owner(case))
                .values(
                    state="decided" if ticket else "stopped",
                    stop_reason=code,
                    ticket=ticket.model_dump(mode="json") if ticket else None,
                    action=ticket.action if ticket else None,
                    ended_at=self.clock(),
                    claim_owner=None,
                    claim_expires_at=None,
                    revision=row.revision + 1,
                )
            )
            if decision is not None:
                carry_out(conn, row, decision, request, self.clock(), self.registry, proposal=proposal)
            elif request.blocked_reason == "manager_fixing":
                from aegisflow.manager.settings import read

                if current and code != "disabled" and read(conn).enabled:
                    _refuse_execution(
                        conn,
                        row,
                        request,
                        "ask_owner",
                        code or "manager_no_choice",
                        self.clock(),
                        self.registry,
                    )
                else:
                    conn.execute(
                        update(t.request)
                        .where(t.request.c.project_id == case.project_id, t.request.c.id == case.request_id)
                        .values(
                            status=case.original_status if current else request.status,
                            blocked_reason=case.blocked_reason,
                            revision=request.revision + 1,
                            updated_at=self.clock(),
                        )
                    )

    def _queue(self, case):
        with self.engine.begin() as conn:
            conn.execute(
                update(t.manager_case)
                .where(*self._owner(case))
                .values(
                    state="queued",
                    claim_owner=None,
                    claim_expires_at=None,
                    revision=t.manager_case.c.revision + 1,
                )
            )

    def _prepare(self, case, account, *, split=False):
        """Khóa quỹ → request → case; không gọi model."""
        with self.engine.begin() as conn:
            request = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == case.project_id, t.request.c.id == case.request_id
                )
            ).one()
            workflow = self.registry.workflows[request.workflow]
            funds = lock_funds(
                conn,
                CallScope(
                    project_id=case.project_id,
                    request_id=case.request_id,
                    request_limit=workflow.budget.max_tokens if workflow.budget else None,
                ),
                defaults=self.budget,
                now=self.clock(),
            )
            conn.execute(
                select(t.request)
                .where(t.request.c.project_id == case.project_id, t.request.c.id == case.request_id)
                .with_for_update()
            ).one()
            conn.execute(select(t.manager_case).where(*self._key(case)).with_for_update()).one()
            if not self._valid(conn, case):
                raise Halt("lease_lost")
            count = conn.scalar(
                select(func.count())
                .select_from(t.manager_call)
                .where(
                    t.manager_call.c.project_id == case.project_id,
                    t.manager_call.c.case_id == case.id,
                    t.manager_call.c.state != "not_sent",
                    t.manager_call.c.id.startswith("split-")
                    if split
                    else ~t.manager_call.c.id.startswith("split-"),
                )
            )
            if (count or 0) >= 2:
                raise Halt("unknown")
            call_id = ("split-" if split else "") + uuid4().hex
            held = money.reserve(
                conn,
                call_id,
                funds,
                self.reserve_tokens,
                project_id=case.project_id,
                request_id=case.request_id,
                now=self.clock(),
                defaults=self.budget,
            )
            if isinstance(held, Refused):
                raise Halt("budget")
            conn.execute(
                insert(t.manager_call).values(
                    project_id=case.project_id,
                    id=call_id,
                    case_id=case.id,
                    account_id=account.id,
                    model=account.model,
                    created_at=self.clock(),
                )
            )
        return call_id

    def _send(self, case, account, call_id, messages, still_mine, *, diagnosis=None):
        """Chỉ khóa case trước khi gửi; tất toán trong giao dịch riêng."""
        sendable = still_mine()
        with self.engine.begin() as conn:
            conn.execute(select(t.manager_case).where(*self._key(case)).with_for_update()).one()
            sendable = sendable and self._valid(conn, case)
            if sendable:
                conn.execute(
                    update(t.manager_call)
                    .where(t.manager_call.c.project_id == case.project_id, t.manager_call.c.id == call_id)
                    .values(state="sent")
                )
        if sendable:
            try:
                result = self.call(
                    self.engine,
                    self.store.root,
                    account,
                    messages,
                    output_tokens=4000,
                    call_id=call_id,
                    still_mine=still_mine,
                    now=self.clock(),
                )
            except Exception:
                log.error("manager_call unknown")
                result = provider.Unknown(code="unknown")
        else:
            result = provider.NotSent(code="lease_lost")
        saved = None
        if (
            diagnosis is not None
            and isinstance(result, provider.Answered)
            and not result.truncated
            and not result.problem
        ):
            from aegisflow.manager.diagnose import case_scope

            sources, tasks = case_scope(diagnosis)
            parsed = parse_ticket(result.text, sources=sources, tasks=tasks)
            if isinstance(parsed, Ticket):
                saved = _masked_ticket(parsed).model_dump(mode="json")
        with self.engine.begin() as conn:
            usage_id = None
            if isinstance(result, provider.Answered):
                record = result.usage.model_copy(
                    update={
                        "adapter_namespace": "manager",
                        "adapter_call_key": call_id,
                        "project_id": case.project_id,
                        "request_id": case.request_id,
                        "stage_label": "manager",
                        "model": account.model,
                        "attempt_id": case.attempt_id,
                    }
                )
                money.settle(
                    conn,
                    case.project_id,
                    call_id,
                    (record,),
                    final=True,
                    now=self.clock(),
                    defaults=self.budget,
                )
                usage_id = conn.scalar(
                    select(t.usage_record.c.id).where(
                        t.usage_record.c.project_id == case.project_id,
                        t.usage_record.c.reservation_id == call_id,
                    )
                )
                state = "answered"
            elif isinstance(result, provider.Unknown):
                money.mark_unknown(conn, case.project_id, call_id, now=self.clock())
                state = "unknown"
            else:
                money.release(conn, case.project_id, call_id, now=self.clock(), defaults=self.budget)
                state = "not_sent" if isinstance(result, provider.NotSent) else "refused"
            conn.execute(
                update(t.manager_call)
                .where(t.manager_call.c.project_id == case.project_id, t.manager_call.c.id == call_id)
                .values(state=state, usage_id=usage_id)
            )
            if saved is not None and self._valid(conn, case):
                # Lưu cùng khoản phí; khởi động lại vẫn kiểm quyền trước khi làm.
                conn.execute(update(t.manager_case).where(*self._owner(case)).values(ticket=saved))
        if not still_mine():
            raise Halt("lease_lost")
        if isinstance(result, provider.NotSent):
            raise Halt("busy" if result.code == "busy" else "no_account")
        if isinstance(result, provider.Refused):
            raise Halt("refused")
        if isinstance(result, provider.Unknown):
            raise Halt("unknown")
        return None if result.truncated or result.problem else result.text

    def propose_split(self, case, plan, task_key, task_states, still_mine):
        """Câu hỏi riêng dưới nhịp gia hạn của case; chưa ghi hay thực thi đề xuất."""
        from aegisflow.ask_manager.payload import Message
        from aegisflow.manager.design_bundle import current_design
        from aegisflow.manager.plan_approval import approved_plan
        from aegisflow.manager.refine import Refused, propose

        with self.engine.connect() as conn:
            if approved_plan(conn, case.project_id, case.request_id, version=plan.version) is None:
                return Refused(code="approval_required")
            design = (
                current_design(conn, case.project_id, case.request_id)
                if plan.design_digest is not None
                else None
            )

        def ask(system, messages):
            if not still_mine():
                raise Halt("lease_lost")
            with self.engine.connect() as conn:
                account = self.pick(conn, work="manager", defaults=self.defaults, now=self.clock())
            if isinstance(account, provider.Unavailable):
                raise Halt("busy" if account.code == "busy" else "no_account")
            call_id = self._prepare(case, account, split=True)
            inputs = (
                Message(role="system", content=system),
                *(Message(role=m["role"], content=m["content"]) for m in messages),
            )
            return self._send(case, account, call_id, inputs, still_mine)

        return propose(plan, task_key, task_states, ask, design)

    def run(self, stop: Callable[[], bool] = lambda: False) -> bool:
        if stop():
            return False
        from aegisflow.manager.question import ask_waiting_repair

        if ask_waiting_repair(self.engine, self.clock()):
            return True
        case = self._claim()
        if case is None:
            return False
        self._reconcile(case)
        call_ids = []
        done = Event()

        def still_mine():
            if stop():
                return False
            with self.engine.connect() as conn:
                return self._valid(conn, case)

        def renew():
            while not done.wait(10):
                try:
                    with self.engine.begin() as conn:
                        if stop() or not self._valid(conn, case):
                            return
                        conn.execute(
                            update(t.manager_case)
                            .where(*self._owner(case))
                            .values(
                                claim_expires_at=min(
                                    self.clock() + TTL,
                                    max(case.created_at, case.request_updated_at) + TIMEOUT,
                                )
                            )
                        )
                except Exception:
                    log.error("manager_renew failed")
                    return

        thread = Thread(target=renew, daemon=True)
        thread.start()
        try:
            if max(case.created_at, case.request_updated_at) <= self.clock() - TIMEOUT:
                raise Halt("busy" if case.was_busy else "timeout")
            with self.engine.connect() as conn:
                if not self._valid(conn, case):
                    raise Halt("request_changed")
                data = evidence.collect(
                    conn,
                    case.project_id,
                    case.request_id,
                    case.stage_run_id,
                    registry=self.registry,
                    read_artifact=self._read,
                )
            if data is None:
                raise Halt("evidence_missing")

            from aegisflow.manager.code_map import bounded_map

            options = {"query": self.code_map_query} if self.code_map_query is not None else {}
            extra = bounded_map(
                self.engine,
                data,
                project=case.project_id,
                request=case.request_id,
                run=case.stage_run_id,
                registry=self.registry,
                data_dir=self.store.root,
                install=self.code_map_install,
                read_artifact=self._read,
                stop=lambda: not still_mine(),
                **options,
            )
            data = evidence.add_code_map(data, extra)

            with self.engine.connect() as conn:
                failure_code = conn.scalar(
                    select(t.manager_decision.c.code)
                    .where(
                        t.manager_decision.c.project_id == case.project_id,
                        t.manager_decision.c.event_key.startswith(case.id + ":"),
                        t.manager_decision.c.code.not_in(("manager_accepted", "manager_fallback")),
                    )
                    .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.event_key.desc())
                    .limit(1)
                )

            def ask(system, messages):
                with self.engine.connect() as conn:
                    account = self.pick(conn, work="manager", defaults=self.defaults, now=self.clock())
                if isinstance(account, provider.Unavailable):
                    raise Halt("busy" if account.code == "busy" else "no_account")
                call_id = self._prepare(case, account)
                call_ids.append(call_id)
                from aegisflow.ask_manager.payload import Message

                inputs = (
                    Message(role="system", content=system),
                    *(
                        Message(
                            role=m["role"],
                            content=m["content"]
                            + ("\n" + '{"failure_code":"' + failure_code + '"}' if failure_code else ""),
                        )
                        for m in messages
                    ),
                )
                return self._send(case, account, call_id, inputs, still_mine, diagnosis=data)

            for _ in range(2):
                with self.engine.connect() as conn:
                    calls_used = (
                        conn.scalar(
                            select(func.count())
                            .select_from(t.manager_call)
                            .where(
                                t.manager_call.c.project_id == case.project_id,
                                t.manager_call.c.case_id == case.id,
                                t.manager_call.c.state != "not_sent",
                                ~t.manager_call.c.id.startswith("split-"),
                            )
                        )
                        or 0
                    )
                    saved = conn.scalar(select(t.manager_case.c.ticket).where(*self._owner(case)))
                if saved is None and failure_code and calls_used >= 2:
                    self._finish(
                        case, ticket=decisions.owner_ticket(failure_code), fallback_code=failure_code
                    )
                    break
                try:
                    ticket = Ticket.model_validate(saved) if saved is not None else diagnose(data, ask)
                except Halt as error:
                    if error.code != "unknown" or not failure_code:
                        raise
                    self._finish(
                        case, ticket=decisions.owner_ticket(failure_code), fallback_code=failure_code
                    )
                    break
                if isinstance(ticket, Ticket):
                    proposal = None
                    if ticket.action == "split_tasks":
                        from aegisflow.manager.refine import Refused as SplitRefused
                        from aegisflow.manager.split import snapshot

                        with self.engine.connect() as conn:
                            request = conn.execute(
                                select(t.request).where(
                                    t.request.c.project_id == case.project_id,
                                    t.request.c.id == case.request_id,
                                )
                            ).one()
                            permission = decisions.decide(
                                ticket, decisions.collect(conn, case, request, self.registry, self.clock())
                            )
                            current = (
                                snapshot(conn, case) if isinstance(permission, decisions.Accepted) else None
                            )
                        if current is not None and not isinstance(current, SplitRefused):
                            proposal = self.propose_split(case, *current, still_mine)
                        refused = current if isinstance(current, SplitRefused) else proposal
                        if isinstance(refused, SplitRefused):
                            self._finish(
                                case, ticket=decisions.owner_ticket(refused.code), fallback_code=refused.code
                            )
                            break
                    result = self._finish(case, ticket=ticket, proposal=proposal)
                    if not isinstance(result, decisions.Refused):
                        break
                    failure_code = result.code
                else:
                    if failure_code:
                        self._finish(
                            case, ticket=decisions.owner_ticket(failure_code), fallback_code=failure_code
                        )
                    else:
                        self._finish(case, code=ticket.code)
                    break
            else:
                self._finish(
                    case,
                    ticket=decisions.owner_ticket(failure_code or "ticket_invalid"),
                    fallback_code=failure_code or "ticket_invalid",
                )
        except Halt as error:
            if stop():
                return False
            self._finish(case, code=error.code)
        except Exception as error:
            log.error("manager_cycle %s", type(error).__name__)
            self._reconcile(case, call_ids)
            self._finish(case, code="unknown")
        finally:
            done.set()
            thread.join()
            if stop():
                with self.engine.connect() as conn:
                    owned = conn.scalar(select(t.manager_case.c.id).where(*self._owner(case)))
                if owned is not None:
                    self._reconcile(case, call_ids)
                    self._queue(case)
        return True

    def _read(self, row):
        with self.store.open(row.blob_sha256) as handle:
            return handle.read()
