"""Giàn thử Manager: worker thật, CLI/model/Docker/GitHub giả."""

import json
import time
from threading import Thread
from types import SimpleNamespace

from sqlalchemy import select

from aegisflow.ask_manager import provider
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.manager.cycle import CaseCycle
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY


class WorkerKilled(BaseException):
    pass


def start_manager(lab, engine, monkeypatch, action, *, target=None, ticket=None):
    import tests.delivery.small_lab as lab_module
    from aegisflow.orchestration import worker
    from aegisflow.orchestration.agent_runtime import AgentRuntime
    from aegisflow.orchestration.policy import EnginePolicy

    calls = []
    account = SimpleNamespace(id="fake-account", model="fake-model", kind="api_key", cli="codex")

    def answer(*args, **kwargs):
        calls.append(kwargs["call_id"])
        if t.approval not in lab.acceptance_snapshot:
            with engine.connect() as conn:
                lab.acceptance_snapshot[t.approval] = conn.execute(
                    select(t.approval).order_by(*t.approval.primary_key.columns)
                ).all()
                assert all(row.gate == "plan" for row in lab.acceptance_snapshot[t.approval])
                lab.acceptance_limits = {
                    row.id: row.limit_tokens
                    for row in conn.execute(select(t.budget_fund.c.id, t.budget_fund.c.limit_tokens))
                }
        value = payload(action)
        value["target_task"] = target
        value["evidence"][0]["source"] = "history"
        value["guidance"] = (
            None
            if action in ("prepare_environment", "rerun_check")
            else "Read src/app.ts and implement the task."
            if action == "back_to_task"
            else "Read src/list-notes.mjs and implement the task."
        )
        if ticket is not None:
            value.update(ticket)
        lab.acceptance_messages.append(args[3])
        return provider.Answered(
            text=json.dumps(value),
            truncated=False,
            usage=UsageRecord(
                provider="openai",
                adapter_namespace="ask_manager",
                adapter_call_key=kwargs["call_id"],
                input_total=20,
                output_total=10,
            ),
        )

    crashes = []

    class KillableCycle(CaseCycle):
        def run(self, stop=lambda: False):
            try:
                return super().run(stop)
            except WorkerKilled as error:
                crashes.append(error)
                return False

    cycle = KillableCycle(
        engine, "acceptance", REGISTRY, lab.store, pick=lambda conn, **kwargs: account, call=answer
    )
    lab.acceptance_cycle = cycle
    lab.acceptance_messages = []

    lab.acceptance_inputs = []
    lab.acceptance_snapshot = {}
    with engine.connect() as conn:
        for table in (t.safe_setting, t.budget_policy, t.assignment):
            lab.acceptance_snapshot[table] = conn.execute(
                select(table).order_by(*table.primary_key.columns)
            ).all()

    class UsageAdapter:
        def run(self, stage_input, output_dir, stop):
            lab.acceptance_inputs.append(stage_input)
            override = getattr(lab, "acceptance_override", None)
            if override is not None:
                result = override(stage_input, output_dir)
                if result is not None:
                    return result
            result = lab.adapter.run(stage_input, output_dir, stop)
            if not result.receipts and result.model_called:
                record = UsageRecord(
                    provider="simulated",
                    adapter_namespace="fake",
                    adapter_call_key=stage_input.attempt_id,
                    input_total=100,
                    output_total=16,
                )
                return result.model_copy(update={"receipts": (record,)})
            return result

    def drain(engine, store, adapter, **kwargs):
        policy = kwargs.get("policy") or EnginePolicy()
        runtime = AgentRuntime(engine, UsageAdapter(), REGISTRY, policy, factory=lambda _: UsageAdapter())
        service = worker.WorkerService(
            engine,
            store,
            UsageAdapter(),
            REGISTRY,
            policy,
            str(engine.url),
            runtime=runtime,
            manager_cycle=lab.acceptance_cycle,
            docker=getattr(lab, "acceptance_docker", None),
        )
        errors = []

        def work():
            try:
                service.run(once=False)
            except Exception as error:
                errors.append(type(error).__name__)

        thread = Thread(target=work, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + getattr(lab, "acceptance_deadline", 100)
            while time.monotonic() < deadline:
                if crashes:
                    raise crashes.pop(0)
                if errors:
                    raise AssertionError(f"worker_failed:{errors[0]}")
                with engine.connect() as conn:
                    row = conn.execute(
                        select(t.request.c.status, t.request.c.blocked_reason).where(
                            t.request.c.project_id == lab.project
                        )
                    ).first()
                if row and (
                    row.status in ("waiting_approval", "pr_open", "failed", "cancelled")
                    or row.status == "blocked"
                    and row.blocked_reason != "manager_fixing"
                    and not (
                        row.blocked_reason == "reconciliation_required"
                        and getattr(lab, "acceptance_wait_reconciliation", False)
                    )
                ):
                    return []
                time.sleep(0.2)
            raise AssertionError("worker did not become idle")
        finally:
            service.stopping = True
            thread.join(timeout=30)
            assert not thread.is_alive()

    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)

    monkeypatch.setattr(lab_module, "run_jobs", drain)
    return calls


def assert_boundaries(lab, engine, *, pending=()):
    """Manager chỉ cấp lượt sửa, giữ cửa duyệt và trần ngân sách."""
    with engine.connect() as conn:
        assert lab.acceptance_snapshot
        for table, before in lab.acceptance_snapshot.items():
            assert conn.execute(select(table).order_by(*table.primary_key.columns)).all() == before
        request = conn.execute(select(t.request).where(t.request.c.project_id == lab.project)).one()
        assert request.merge is None
        records = conn.execute(
            select(t.manager_decision).where(t.manager_decision.c.project_id == lab.project)
        ).all()
        assert all(
            record.source in ("policy", "llm")
            and record.cause
            and record.code
            and record.action
            and record.before
            and isinstance(record.after.get("allowed"), bool)
            for record in records
        )
        decisions = conn.execute(select(t.manager_decision).where(t.manager_decision.c.source == "llm")).all()
        assert decisions
        for decision in decisions:
            assert decision.cause == "accepted" and decision.code == "manager_accepted"
            assert decision.before["signature"] and decision.before["evidence_sources"]
            assert decision.after == {"allowed": True}
            case = conn.execute(
                select(t.manager_case).where(t.manager_case.c.stage_run_id == decision.stage_run_id)
            ).one()
            assert case.ticket["cause"] and case.ticket["evidence"]
            assert all(piece["source"] == "history" for piece in case.ticket["evidence"])
            assert conn.scalar(
                select(t.manager_decision.c.id).where(t.manager_decision.c.event_key == f"manager:{case.id}")
            )
        grants = conn.execute(select(t.retry_grant).where(t.retry_grant.c.cause == "manager")).all()
        assert len(grants) == 1
        events = conn.execute(select(t.event).where(t.event.c.project_id == lab.project)).all()
        assert any(event.type == "manager.decision" for event in events)
        assert not any("merge" in event.type for event in events)
        funds = conn.execute(select(t.budget_fund)).all()
        assert any(fund.limit_tokens is not None and fund.spent_tokens > 0 for fund in funds)
        for fund in funds:
            if fund.id in lab.acceptance_limits:
                assert fund.limit_tokens == lab.acceptance_limits[fund.id]
            assert fund.limit_tokens is None or fund.spent_tokens + fund.held_tokens <= fund.limit_tokens
        assert set(
            conn.scalars(select(t.reservation.c.id).where(t.reservation.c.status != "settled"))
        ) == set(pending)
    if request.status == "pr_open":
        assert len(lab.github.pulls) == 1 and lab.github.pulls[0].draft
