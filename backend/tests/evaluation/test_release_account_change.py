"""P1-4: CLI dự phòng thiếu skill bắt buộc thì worker dừng trước model và nói rõ lý do."""

from datetime import UTC, datetime
from functools import partial

from sqlalchemy import insert, select

from aegisflow.context.config import load_context_config
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.orchestration import policy
from aegisflow.runtime.refusal import Refusal
from tests.delivery.small_lab import ROOT, small_lab  # noqa: F401
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_claim_route import account, profile
from tests.orchestration.test_routed_adapter import CERTIFIED, StubAdapter

SKILL = "release-mandatory"


def enable_accounts(lab):
    profile(lab.engine, "claude")
    with lab.engine.begin() as conn:
        first = account(conn, position=1)
        second = account(conn, position=2)
    return first, second


def test_account_change_without_mandatory_skill_stops_before_the_model(small_lab, monkeypatch):  # noqa: F811
    lab = small_lab
    first, second = enable_accounts(lab)
    monkeypatch.setattr(
        policy,
        "EnginePolicy",
        partial(
            policy.EnginePolicy,
            select_accounts=True,
            model_defaults=(("claude", "cheap", "cheap"), ("claude", "strong", "strong")),
        ),
    )
    base = load_context_config(ROOT, REGISTRY, {})
    skill = base.skills[0].model_copy(
        update={"id": SKILL, "function": SKILL, "stages": ("implement",), "when": {}, "requires": ()}
    )
    installed = lab.adapter.config.model_copy(
        update={"skills": (skill.model_copy(update={"available": True, "reason": None}),)}
    )
    missing = installed.model_copy(update={"skills": (skill.model_copy(update={"available": False}),)})
    lab.adapter.config = installed
    lab.adapter.settings = lab.adapter.settings.model_copy(
        update={
            "skill_roots": f"{skill.source.root}={lab.root}",
            "claude_model_cheap": "cheap",
            "claude_model_strong": "strong",
        }
    )
    lab.adapter.certified = CERTIFIED | {("codex", "read"), ("codex", "edit")}
    calls = {"claude": 0, "codex": 0}
    original = lab.adapter.build

    def claude(**options):
        normal = original(**options)

        def run(data, output, stop):
            if data.stage_id != "implement":
                return normal.run(data, output, stop)
            calls["claude"] += 1
            with lab.engine.begin() as conn:
                conn.execute(
                    insert(t.runtime_attempt).values(
                        project_id=data.project_id,
                        attempt_id=data.attempt_id,
                        profile_id="claude-linux",
                        account_id=data.route.account_id,
                        account_epoch=data.route.account_epoch,
                        container_name="test-fallback",
                        extinction="confirmed",
                        closed_at=datetime.now(UTC),
                    )
                )
            # Từ đây skill biến mất: lượt dự phòng không còn nó.
            lab.adapter.config = missing
            receipt = UsageRecord(
                provider="anthropic",
                adapter_namespace="fake",
                adapter_call_key=data.attempt_id,
                input_total=100,
                output_total=16,
            )
            return StageResult(
                receipts=(receipt,),
                error_kind=ErrorKind.QUOTA,
                refusal=Refusal(kind="quota", source="claude_rate_limit"),
            )

        return StubAdapter(run)

    def codex(**options):
        def run(data, output, stop):
            calls["codex"] += 1
            return StageResult(error_kind=ErrorKind.AUTH)

        return StubAdapter(run)

    lab.adapter.build = claude
    lab.adapter.builds = {"claude": claude, "codex": codex}
    row = lab.run()

    assert calls == {"claude": 1, "codex": 0}
    assert row.status != "pr_open" and not lab.pushes and not lab.github.pulls
    with lab.engine.connect() as conn:
        attempts = conn.execute(
            select(t.attempt, t.stage_run.c.id.label("run_id"))
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(t.attempt.c.request_id == row.id, t.stage_run.c.stage_id == "implement")
            .order_by(t.attempt.c.generation)
        ).all()
    assert [(a.cli, a.account_id) for a in attempts] == [("claude", first), ("claude", second)]
    assert attempts[1].error_kind == "artifact_invalid"
    view = lab.client.get(f"/api/v1/projects/{lab.project}/stage-runs/{attempts[1].run_id}/context").json()
    blocked = next(item for item in view["attempts"] if item["number"] == 2)
    assert (blocked["status"], blocked["reason"], blocked["blockedItems"]) == (
        "blocked",
        "skill_unavailable",
        [SKILL],
    )
