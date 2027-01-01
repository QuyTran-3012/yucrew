from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Literal, cast

import pytest

from aegisflow.orchestration.route_rules import RoleRule, RouteRules
from aegisflow.orchestration.selector import Account, Chosen, Facts, Step, Wait, select_route

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RULES = RouteRules(roles={"reviewer": RoleRule(cli=("claude", "codex"), tier="strong")})
STAGE = SimpleNamespace(role="reviewer")


def account(identity, cli, **kwargs):
    return Account(
        id=identity,
        cli=cli,
        position=0,
        epoch=1,
        models=(("model", "available"),),
        allowed_models=("model",),
        **kwargs,
    )


def route(accounts, step=None):
    step = step or Step()
    return select_route(
        Facts(accounts=accounts),
        step,
        RULES,
        STAGE,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )


def test_quota_fallback_and_pinned_cli():
    exhausted = account("a", "claude", quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    other = account("b", "codex")
    chosen = route((exhausted, other))
    assert isinstance(chosen, Chosen) and chosen.cli == "codex"
    assert (chosen.reason, chosen.skipped) == ("earlier_unavailable", (("a", "quota"),))
    back = route((account("a", "claude"), other))
    assert isinstance(back, Chosen) and (back.cli, back.reason, back.skipped) == ("claude", "rule_order", ())
    only_codex = route((other,))
    assert isinstance(only_codex, Chosen) and only_codex.skipped == (("claude", "no_account"),)
    waiting = route((exhausted, other), Step(cli="claude", account_id="a"))
    assert isinstance(waiting, Wait)
    assert waiting.skipped == (("a", "quota"),)


def test_busy_does_not_fallback():
    assert isinstance(route((account("a", "claude", running_count=2), account("b", "codex"))), Wait)


def test_refusal_codes_and_order():
    from aegisflow.orchestration.selector import Refused

    cases = (
        ({"enabled": False}, "account_disabled"),
        ({"needs_signin": True}, "needs_signin"),
        ({"models": (("model", "not_allowed"),)}, "model_not_allowed"),
        ({"models": ()}, "model_not_checked"),
    )
    for changes, code in cases:
        values = {
            "id": "a",
            "cli": "claude",
            "position": 0,
            "epoch": 1,
            "models": (("model", "available"),),
            "allowed_models": ("model",),
        } | changes
        result = route((Account.model_validate(values),))
        assert isinstance(result, Refused)
        assert result.skipped == (("a", code), ("codex", "no_account"))
    first = account("a", "claude")
    second = account("b", "claude")
    chosen = route((second, first))
    assert isinstance(chosen, Chosen) and chosen.account_id == "a"
    assert route((second,)) == route((second,))
    chosen = route((second,))
    assert isinstance(chosen, Chosen) and chosen.account_id == "b"


def test_wait_switch_and_probe():
    future = NOW + timedelta(minutes=2)
    for changes, reason in (({"changing": True}, "busy"), ({"rate_limited_until": future}, "rate_limit")):
        result = route((account("a", "claude", **changes), account("b", "codex")))
        assert isinstance(result, Wait) and result.reason == reason
    exhausted = account("a", "claude", quota_exhausted_at=NOW, next_try_at=NOW)
    result = route((exhausted,), Step(cli="claude", tried=("a",)))
    assert isinstance(result, Chosen) and result.probe
    result = route((account("a", "claude"), account("b", "claude")), Step(cli="claude", tried=("a",)))
    assert isinstance(result, Chosen) and result.account_id == "b"
    result = route((account("a", "claude"),), Step(cli="claude", tried=("a",)))
    assert isinstance(result, Wait) and result.reason == "quota"


def test_facts_and_step_queries_are_bounded(db, make_project, make_request):
    from sqlalchemy import event, insert

    from aegisflow.db import tables as t
    from aegisflow.orchestration.selector import load_facts, load_step
    from tests.orchestration.conftest import REGISTRY

    project = make_project("selector")
    request = make_request(project)
    counts = []
    for size in (2, 40):
        for i in range(len(counts) * 2, size):
            db.execute(
                insert(t.runtime_account).values(
                    id=f"selector-{i}", provider="openai", label="test", status="active", position=i
                )
            )
        db.execute(
            insert(t.runtime_account_model).values(
                allowed=False, account_id=f"selector-{size - 1}", model="model"
            )
        )
        queries = []

        def count(*args, items=queries):
            items.append(1)

        event.listen(db, "before_cursor_execute", count)
        facts = load_facts(db, NOW)
        event.remove(db, "before_cursor_execute", count)
        counts.append(len(queries))
        assert len(facts.accounts) == size
        assert dict(facts.accounts[-1].models)["model"] == "not_checked"
    # Thêm hai truy vấn cố định cho phân công và model Tự động.
    assert counts == [7, 7]
    stage_id = next(iter(REGISTRY.stages))
    db.execute(
        insert(t.logical_step_account).values(
            project_id=project,
            request_id=request,
            step_index=0,
            stage_id=stage_id,
            pinned_cli="codex",
            pinned_account_id="selector-0",
            round_no=2,
        )
    )
    db.execute(
        insert(t.logical_step_account_tried).values(
            project_id=project, request_id=request, step_index=0, round_no=2, account_id="selector-0"
        )
    )
    assert load_step(db, project, request, 0, 0) == Step(
        cli="codex", account_id="selector-0", tried=("selector-0",)
    )
    assert load_step(db, project, request, 0, 1) == Step()


def test_pinned_codex_never_selects_claude():
    result = route((account("a", "claude"), account("b", "codex")), Step(cli="codex", account_id="b"))
    assert isinstance(result, Chosen) and result.cli == "codex"


def test_policy_tiers_and_independence():
    rules = RouteRules(
        roles={
            "developer": RoleRule(cli=("codex", "claude"), tier="risk"),
            "reviewer": RoleRule(cli=("claude", "codex"), tier="strong"),
        }
    )
    facts = Facts(accounts=(account("a", "claude"), account("b", "codex")))
    defaults: dict[str, dict[str, str | None]] = {
        cli: {tier: "model" for tier in ("cheap", "strong")} for cli in ("claude", "codex")
    }
    for risk, repair, expected in (
        ("low", False, "cheap"),
        ("med", False, "cheap"),
        ("high", False, "strong"),
        (None, False, "strong"),
        ("low", True, "strong"),
    ):
        result = select_route(
            facts,
            Step(),
            rules,
            SimpleNamespace(role="developer"),
            cast(Literal["low", "med", "high"] | None, risk),
            repair,
            frozenset(("claude", "codex")),
            frozenset(("claude", "codex")),
            None,
            defaults,
            NOW,
        )
        assert isinstance(result, Chosen) and (result.cli, result.tier) == ("codex", expected)
    result = route(facts.accounts)
    assert isinstance(result, Chosen) and result.independence == "same"


def test_settings_default_model_without_legacy_account():
    from pathlib import Path

    from aegisflow.settings import Settings

    settings = Settings(database_url="test", data_dir=Path("/tmp"), codex_model_strong="model")
    assert settings.default_model_for("codex", "strong") == "model"
    import pytest

    with pytest.raises(ValueError, match="cli_not_configured"):
        settings.model_for("codex", "strong")


def test_restrictions_missing_model_and_auto_switch():
    from aegisflow.orchestration.selector import Refused

    defaults = {"claude": {"strong": None}, "codex": {"strong": "model"}}
    args = (RULES, STAGE, None, False)
    result = select_route(Facts(), Step(), *args, frozenset(), frozenset(), None, defaults, NOW)
    assert isinstance(result, Refused) and result.reason == "cli_not_allowed"
    result = select_route(Facts(), Step(), *args, frozenset(("claude",)), frozenset(), None, defaults, NOW)
    assert isinstance(result, Refused) and result.reason == "cli_not_certified"
    result = select_route(
        Facts(), Step(), *args, frozenset(("claude",)), frozenset(("claude",)), None, defaults, NOW
    )
    assert isinstance(result, Refused) and result.reason == "no_account"
    result = select_route(
        Facts(accounts=(account("a", "claude"),)),
        Step(),
        *args,
        frozenset(("claude",)),
        frozenset(("claude",)),
        None,
        defaults,
        NOW,
    )
    assert isinstance(result, Refused) and result.skipped == (
        ("a", "model_missing"),
        ("codex", "cli_not_allowed"),
    )
    exhausted = account("a", "claude", quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    facts = Facts(accounts=(exhausted, account("b", "claude")), auto_switch=(("claude", False),))
    result = select_route(
        facts,
        Step(cli="claude", account_id="a"),
        *args,
        frozenset(("claude",)),
        frozenset(("claude",)),
        None,
        {"claude": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Wait) and result.account_id == "a"


def test_quota_order_ignores_legacy_account_model_override():
    due = NOW + timedelta(hours=1)
    first = account("a", "claude", quota_exhausted_at=NOW, next_try_at=due)
    second = account("b", "codex", quota_exhausted_at=NOW, next_try_at=due)
    result = route((first, second))
    assert isinstance(result, Wait) and result.cli == "claude"
    override = Account(
        id="c",
        cli="claude",
        position=1,
        epoch=2,
        models=(("custom", "available"),),
        allowed_models=("custom",),
    )
    result = route((first, override, second))
    assert isinstance(result, Wait) and result.cli == "claude"
    assert result.skipped == (("a", "quota"), ("c", "model_not_checked"), ("b", "quota"))


def test_system_design_review_prefers_the_other_cli_and_waits_for_its_quota():
    from aegisflow.orchestration.selector import Assignment

    review = SimpleNamespace(role="reviewer", id="system_design_review")
    facts = Facts(accounts=(account("a", "claude"), account("b", "codex")))
    result = select_route(
        facts,
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and (result.cli, result.independence) == ("codex", "different")
    result = select_route(
        facts,
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "codex",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and (result.cli, result.independence) == ("claude", "different")

    quota = account("b", "codex", quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    result = select_route(
        Facts(accounts=(account("a", "claude"), quota)),
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Wait) and result.cli == "codex" and result.reason == "quota"
    due = account("b", "codex", quota_exhausted_at=NOW, next_try_at=NOW)
    result = select_route(
        Facts(accounts=(account("a", "claude"), due)),
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and (result.cli, result.independence) == ("codex", "different")

    role_assignment = Assignment(
        scope="role", item="reviewer", level="", choices=(("a", "model"), ("b", "model")), revision=1
    )
    assigned = Facts(accounts=facts.accounts, assignments=(role_assignment,))
    result = select_route(
        assigned,
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and result.cli == "codex"

    stage_assignment = Assignment(
        scope="stage",
        item="system_design_review",
        level="",
        choices=(("a", "model"), ("b", "model")),
        revision=1,
    )
    assigned = Facts(accounts=facts.accounts, assignments=(stage_assignment,))
    result = select_route(
        assigned,
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and result.cli == "claude"


def test_system_design_review_falls_back_only_when_other_cli_is_unusable():
    review = SimpleNamespace(role="reviewer", id="system_design_review")
    unusable = (
        (
            Facts(accounts=(account("a", "claude"),)),
            frozenset(("claude", "codex")),
            frozenset(("claude", "codex")),
            {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        ),
        (
            Facts(accounts=(account("a", "claude"), account("b", "codex"))),
            frozenset(("claude",)),
            frozenset(("claude", "codex")),
            {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        ),
        (
            Facts(accounts=(account("a", "claude"), account("b", "codex"))),
            frozenset(("claude", "codex")),
            frozenset(("claude",)),
            {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        ),
        (
            Facts(accounts=(account("a", "claude"), account("b", "codex", enabled=False))),
            frozenset(("claude", "codex")),
            frozenset(("claude", "codex")),
            {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        ),
        (
            Facts(accounts=(account("a", "claude"), account("b", "codex"))),
            frozenset(("claude", "codex")),
            frozenset(("claude", "codex")),
            {"claude": {"strong": "model"}, "codex": {"strong": None}},
        ),
    )
    for facts, allowed, certified, defaults in unusable:
        result = select_route(
            facts,
            Step(),
            RULES,
            review,
            None,
            False,
            allowed,
            certified,
            "claude",
            cast(dict[str, dict[str, str | None]], defaults),
            NOW,
        )
        assert isinstance(result, Chosen) and (result.cli, result.independence) == ("claude", "same")


def test_switch_off_without_a_pinned_account_still_finds_one():
    facts = Facts(accounts=(account("a", "claude"),), auto_switch=(("claude", False),))
    both = frozenset(("claude", "codex"))
    result = select_route(
        facts,
        Step(cli="claude"),
        RULES,
        STAGE,
        None,
        False,
        both,
        both,
        None,
        {"claude": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and result.account_id == "a"


def test_live_probe_wait_is_future_and_bounded():
    for seconds in (5, 90, 900):
        result = route(
            (
                account(
                    "a",
                    "claude",
                    quota_exhausted_at=NOW - timedelta(hours=1),
                    next_try_at=NOW - timedelta(minutes=1),
                    probe_attempt_id="probe",
                    probe_lease_expires_at=NOW + timedelta(seconds=seconds),
                ),
            ),
            Step(cli="claude", account_id="a"),
        )
        assert isinstance(result, Wait)
        assert result.next_try_at == NOW + timedelta(seconds=min(300, max(30, seconds)))


def test_already_tried_without_due_time_waits_in_future():
    result = route((account("a", "claude"),), Step(cli="claude", tried=("a",)))
    assert isinstance(result, Wait)
    assert result.next_try_at is not None and result.next_try_at > NOW


def test_account_under_probe_counts_as_exhausted_not_busy():
    probing = account(
        "a",
        "claude",
        running_count=2,
        quota_exhausted_at=NOW - timedelta(hours=1),
        next_try_at=NOW - timedelta(minutes=1),
        probe_attempt_id="probe",
        probe_lease_expires_at=NOW + timedelta(minutes=2),
    )
    fresh = route((probing, account("b", "codex")), Step())
    assert isinstance(fresh, Chosen) and fresh.account_id == "b"
    pinned = route((probing, account("b", "codex")), Step(cli="claude", account_id="a"))
    assert isinstance(pinned, Wait) and pinned.reason == "quota"


def test_parallel_limit_and_single_quota_probe():
    for limit in range(1, 5):
        for running in range(5):
            result = route((account("a", "claude", max_parallel=limit, running_count=running),))
            assert isinstance(result, Chosen if running < limit else Wait)
    result = route(
        (account("a", "claude", max_parallel=4, running_count=1, quota_exhausted_at=NOW, next_try_at=NOW),)
    )
    assert isinstance(result, Wait)


def test_disabled_model_refuses_after_evidence_and_changes_next_selection():
    from aegisflow.orchestration.selector import Refused

    first = account("a", "claude").model_copy(update={"allowed_models": ("model",)})
    second = account("b", "codex").model_copy(update={"allowed_models": ("model",)})
    running = route((first, second))
    assert isinstance(running, Chosen) and running.account_id == "a"
    off = first.model_copy(update={"allowed_models": ()})
    following = route((off, second))
    assert isinstance(following, Chosen) and following.account_id == "b"
    assert following.skipped == (("a", "model_off"),)
    assert running.account_id == "a" and running.model == "model"
    refused = route((off,))
    assert isinstance(refused, Refused) and refused.reason == "model_off"
    unchecked = off.model_copy(update={"models": (("model", "not_checked"),)})
    assert route((unchecked,)).reason == "model_not_checked"
    denied = off.model_copy(update={"models": (("model", "not_allowed"),)})
    assert route((denied,)).reason == "model_not_allowed"


def test_turning_off_model_after_first_stage_changes_next_stage(engine, db):
    from sqlalchemy import insert, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.selector import load_facts

    with engine.begin() as conn:
        for identity, provider in (("first", "anthropic"), ("second", "openai")):
            conn.execute(
                insert(t.runtime_account).values(
                    id=identity, provider=provider, label=identity, status="active", kind="api_key"
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    account_id=identity,
                    model="model",
                    status="available",
                    source="check",
                    checked_at=NOW,
                    allowed=True,
                )
            )
        running = route(load_facts(conn, NOW).accounts)
        assert isinstance(running, Chosen) and running.account_id == "first"
        conn.execute(
            update(t.runtime_account_model)
            .where(t.runtime_account_model.c.account_id == "first")
            .values(allowed=False)
        )
        next_stage = route(load_facts(conn, NOW).accounts)
        assert isinstance(next_stage, Chosen) and next_stage.account_id == "second"
        assert next_stage.skipped == (("first", "model_off"),)
        assert (running.account_id, running.model) == ("first", "model")


def test_account_has_no_per_tier_models():
    from aegisflow.orchestration.selector import Account

    assert "cheap_model" not in Account.model_fields
    assert "strong_model" not in Account.model_fields


def test_manager_wish_keeps_matching_account_pin_when_switching_is_off():
    from aegisflow.orchestration.selector import Assignment, ManagerWish

    accounts = (account("b", "codex", running_count=2), account("c", "codex"))
    facts = Facts(
        accounts=accounts,
        assignments=(
            Assignment(
                scope="role", item="reviewer", level="", choices=(("b", "model"), ("c", "model")), revision=1
            ),
        ),
        auto_switch=(("codex", False),),
    )
    result = select_route(
        facts,
        Step(cli="claude", account_id="b"),
        RULES,
        STAGE,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        None,
        {},
        NOW,
        wish=ManagerWish(action="other_cli", cli="claude", model="model"),
    )
    assert isinstance(result, Wait) and result.reason == "busy"


def test_design_review_uses_free_author_account_after_busy_one():
    review = SimpleNamespace(role="reviewer", id="system_design_review")
    facts = Facts(accounts=(account("a", "claude", running_count=1, max_parallel=1), account("c", "claude")))
    result = select_route(
        facts,
        Step(),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and result.account_id == "c"


@pytest.mark.parametrize("unavailable", [{"enabled": False}, {"needs_signin": True}])
def test_design_review_releases_pin_when_other_cli_disabled(unavailable):
    review = SimpleNamespace(role="reviewer", id="system_design_review")
    facts = Facts(accounts=(account("a", "claude"), account("b", "codex", **unavailable)))
    result = select_route(
        facts,
        Step(cli="codex", account_id="b"),
        RULES,
        review,
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        "claude",
        {"claude": {"strong": "model"}, "codex": {"strong": "model"}},
        NOW,
    )
    assert isinstance(result, Chosen) and result.account_id == "a"
