# ruff: noqa: F811

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import insert

from aegisflow.db import tables as t
from aegisflow.orchestration import selector as s
from tests.orchestration.conftest import REGISTRY, expanded_stage
from tests.orchestration.test_selector import NOW, RULES, account
from tests.usage.test_worker_budget import model_case  # noqa: F401


def choose(
    accounts,
    choices=(("a", "model"), ("b", "model")),
    step=None,
    allowed=("claude", "codex"),
    auto_switch=(("claude", True), ("codex", True)),
):
    assignment = s.Assignment(scope="role", item="reviewer", level="", choices=choices, revision=1)
    return s.select_route(
        s.Facts(accounts=accounts, assignments=(assignment,), auto_switch=auto_switch),
        step or s.Step(),
        RULES,
        SimpleNamespace(id="review-stage", role="reviewer"),
        None,
        False,
        frozenset(allowed),
        frozenset(allowed),
        None,
        {"claude": {"strong": "model", "cheap": None}, "codex": {"strong": "model", "cheap": None}},
        NOW,
    )


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"enabled": False}, "account_disabled"),
        ({"needs_signin": True}, "needs_signin"),
        ({"models": ()}, "model_not_checked"),
        ({"allowed_models": ()}, "model_off"),
    ],
)
def test_list_skips_unusable(changes, code):
    first = account("a", "claude").model_copy(update=changes)
    result = choose((first, account("b", "codex")))
    assert isinstance(result, s.Chosen) and result.account_id == "b"
    assert result.skipped == (("a", code),)
    assert result.assignment == "role" and result.assignment_version is not None


def test_removed_account_and_no_automatic_fallback():
    result = choose((account("b", "codex"),))
    assert isinstance(result, s.Chosen) and result.skipped == (("a", "no_account"),)
    result = choose((account("b", "codex"),), choices=(("a", "model"),))
    assert isinstance(result, s.Refused) and result.reason == "no_account"


def test_scope_requires_approval_only_if_no_choice_inside():
    result = choose((account("a", "claude"), account("b", "codex")), allowed=("codex",))
    assert isinstance(result, s.Chosen) and result.account_id == "b"
    assert result.skipped == (("a", "cli_not_allowed"),)
    result = choose((account("a", "claude"),), choices=(("a", "model"),), allowed=("codex",))
    assert isinstance(result, s.Refused) and result.reason == "approval_scope"
    result = choose(
        (account("a", "claude"),),
        choices=(("removed", "model"), ("a", "model")),
        allowed=("codex",),
    )
    assert isinstance(result, s.Refused) and result.reason == "approval_scope"
    assert result.skipped == (("removed", "no_account"), ("a", "cli_not_allowed"))


@pytest.mark.parametrize(
    "changes", [{"running_count": 2}, {"changing": True}, {"rate_limited_until": NOW.replace(year=2027)}]
)
def test_busy_only_tries_same_cli_even_noncontiguous(changes):
    first = account("a", "claude").model_copy(update=changes)
    other = account("b", "codex")
    assert isinstance(choose((first, other)), s.Wait)
    result = choose(
        (first, other, account("c", "claude")), choices=(("a", "model"), ("b", "model"), ("c", "model"))
    )
    assert isinstance(result, s.Chosen) and result.account_id == "c"


def test_quota_before_and_inside_stage_and_switch_off():
    first = account("a", "claude", quota_exhausted_at=NOW)
    accounts = (first, account("b", "codex"))
    result = choose(accounts)
    assert isinstance(result, s.Chosen) and result.account_id == "b"
    assert isinstance(choose(accounts, step=s.Step(cli="claude", account_id="a")), s.Wait)


@pytest.mark.parametrize("auto_switch", [True, False])
def test_single_account_role_assignment_stays_pinned(auto_switch):
    first = account("a", "claude", quota_exhausted_at=NOW, next_try_at=NOW + timedelta(hours=1))
    result = choose(
        (first, account("b", "claude")),
        choices=(("a", "model"),),
        step=s.Step(cli="claude", account_id="a"),
        auto_switch=(("claude", auto_switch), ("codex", True)),
    )
    assert isinstance(result, s.Wait) and result.account_id == "a"


def test_model_refusal_only_drops_pair_and_auth_drops_account():
    first = account("a", "claude").model_copy(
        update={
            "models": (("model", "available"), ("other", "available")),
            "allowed_models": ("model", "other"),
        }
    )
    choices = (("a", "model"), ("a", "other"))
    result = choose((first,), choices=choices, step=s.Step(cli="claude", tried_pairs=(("a", "model"),)))
    assert isinstance(result, s.Chosen) and result.model == "other"
    result = choose((first,), choices=choices, step=s.Step(cli="claude", tried=("a",)))
    assert isinstance(result, s.Wait)
    result = choose((first.model_copy(update={"needs_signin": True}),), choices=choices)
    assert isinstance(result, s.Refused) and result.reason == "needs_signin"


def test_effort_follows_selected_choice_and_legacy_digest_is_stable():
    from aegisflow.contracts.base import digest_of

    legacy = s.Assignment(scope="role", item="reviewer", level="", choices=(("a", "model"),), revision=7)
    assert digest_of(legacy) == "5cc09ef004c093ba9560756aa0d9088f687af84b4da066d0a1c2ac231c418ac4"
    row = legacy.model_copy(update={"choices": (("a", "model"), ("b", "model")), "efforts": ("low", "high")})
    facts = s.Facts(accounts=(account("a", "claude"), account("b", "codex")), assignments=(row,))
    args = (
        facts,
        RULES,
        SimpleNamespace(id="review-stage", role="reviewer"),
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        None,
        {"claude": {"strong": "model", "cheap": None}, "codex": {"strong": "model", "cheap": None}},
        NOW,
    )
    same = s.select_route(args[0], s.Step(cli="claude", account_id="a"), *args[1:])
    switched = s.select_route(args[0], s.Step(cli="codex"), *args[1:])
    assert isinstance(same, s.Chosen) and same.account_id == "a" and same.effort == "low"
    assert isinstance(switched, s.Chosen) and switched.account_id == "b" and switched.effort == "high"


def test_automatic_ignores_account_models_and_blocks_api_with_enabled_subscription():
    from tests.orchestration.test_selector import route

    first = account("a", "claude", kind="api_key")
    sub = account("b", "claude", kind="claude_login", needs_signin=True)
    result = route((first, sub))
    assert isinstance(result, s.Refused) and result.reason == "api_key_not_automatic"
    result = route((first, sub.model_copy(update={"enabled": False})))
    assert isinstance(result, s.Chosen) and result.model == "model"


def test_storage_and_live_stage_precedence(db):
    from aegisflow.orchestration.selector import load_facts

    db.execute(
        insert(t.assignment).values(
            scope="role",
            item="reviewer",
            level="",
            choices=[{"account_id": "a", "model": "model"}],
            revision=1,
            changed_by="owner",
        )
    )
    facts = load_facts(db, NOW).model_copy(
        update={"accounts": (account("a", "claude"), account("b", "codex"))}
    )
    args = (
        s.Step(),
        RULES,
        SimpleNamespace(id="review-stage", role="reviewer"),
        None,
        False,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        None,
        {},
        NOW,
    )
    running = s.select_route(facts, *args)
    db.execute(
        insert(t.assignment).values(
            scope="stage",
            item="review-stage",
            level="",
            choices=[{"account_id": "b", "model": "model"}],
            revision=1,
            changed_by="owner",
        )
    )
    following = s.select_route(load_facts(db, NOW).model_copy(update={"accounts": facts.accounts}), *args)
    assert isinstance(running, s.Chosen)
    assert isinstance(following, s.Chosen)
    assert (running.account_id, running.assignment) == ("a", "role")
    assert (following.account_id, following.assignment) == ("b", "stage")
    assert running.assignment_version != following.assignment_version


@pytest.mark.parametrize(
    "role,normal,hard",
    [
        ("analyst", "cheap", "cheap"),
        ("planner", "strong", "strong"),
        ("tester", "strong", "strong"),
        ("designer", "strong", "strong"),
        ("developer", "cheap", "strong"),
        ("reviewer", "strong", "strong"),
    ],
)
@pytest.mark.parametrize("cli,identity", [("claude", "a"), ("codex", "b")])
def test_automatic_matches_literal_legacy_results(role, normal, hard, cli, identity):
    assert REGISTRY.route_rules is not None
    for hard_risk, expected in ((False, normal), (True, hard)):
        candidate = s.Account(
            id=identity,
            cli=cli,
            position=0,
            epoch=1,
            models=(("cheap", "available"), ("strong", "available")),
            allowed_models=("cheap", "strong"),
        )
        result = s.select_route(
            s.Facts(accounts=(candidate,)),
            s.Step(),
            REGISTRY.route_rules,
            SimpleNamespace(role=role),
            "high" if hard_risk else "low",
            False,
            frozenset(("claude", "codex")),
            frozenset(("claude", "codex")),
            None,
            {
                "claude": {"cheap": "cheap", "strong": "strong"},
                "codex": {"cheap": "cheap", "strong": "strong"},
            },
            NOW,
        )
        assert isinstance(result, s.Chosen)
        assert (result.account_id, result.model) == (identity, expected)
        assert (result.assignment, result.assignment_version) == ("automatic", None)


def test_claim_api_refusal_code(engine, db, run_seed):
    from sqlalchemy import update

    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile, routed

    profile(engine, "claude")
    p, _, run = run_seed()
    stage, step_index = expanded_stage("planner")
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == run).values(stage_id=stage, step_index=step_index)
        )
        add_account(conn, kind="api_key")
        add_account(conn, kind="claude_login", position=1, needs_signin_at=NOW, needs_signin_code="auth")
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed) and result.reason == "api_key_not_automatic"


def test_claim_records_live_assignment_without_changing_running_attempt(engine, db, run_seed):
    from uuid import uuid4

    from sqlalchemy import select, update

    from aegisflow.orchestration.claim import Lease, NotClaimed
    from aegisflow.orchestration.claim_route import preview
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import finish, policy, profile, routed

    profile(engine, "claude")
    p, request_id, run = run_seed()
    first_stage, first_index = expanded_stage("analyst")
    second_stage, second_index = expanded_stage("planner")
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run)
            .values(stage_id=first_stage, step_index=first_index)
        )
        a, b = add_account(conn), add_account(conn)
        for role in ("analyst", "planner"):
            conn.execute(
                insert(t.assignment).values(
                    scope="role",
                    item=role,
                    level="",
                    choices=[{"account_id": a, "model": "strong"}],
                    revision=1,
                    changed_by="owner",
                )
            )
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        stage_run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()
        predicted = preview(conn, REGISTRY, policy(), request, stage_run, NOW)
        lease = routed(conn, p, run)
        assert isinstance(lease, Lease)
        chosen = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        evidence = (
            conn.execute(
                select(t.manager_decision).where(t.manager_decision.c.attempt_id == lease.attempt_id)
            )
            .one()
            .after
        )
        assert isinstance(predicted, s.Chosen)
        assert (predicted.account_id, predicted.model) == (chosen.account_id, chosen.model) == (a, "strong")
        assert (evidence["assignment"], evidence["assignment_version"]) == (
            "role",
            predicted.assignment_version,
        )
        conn.execute(update(t.assignment).values(choices=[{"account_id": b, "model": "cheap"}], revision=2))
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed)
        immutable = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert (immutable.account_id, immutable.model) == (a, "strong")
        finish(conn, lease)
        next_run = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                request_id=request_id,
                id=next_run,
                stage_id=second_stage,
                scope="request",
                revision=1,
                status="queued",
                step_index=second_index,
            )
        )
        next_lease = routed(conn, p, next_run)
        assert isinstance(next_lease, Lease)
        following = conn.execute(select(t.attempt).where(t.attempt.c.id == next_lease.attempt_id)).one()
        assert (following.account_id, following.model) == (b, "cheap")
        next_evidence = (
            conn.execute(
                select(t.manager_decision).where(t.manager_decision.c.attempt_id == next_lease.attempt_id)
            )
            .one()
            .after
        )
        assert next_evidence["assignment_version"] != evidence["assignment_version"]


def test_pair_recovery_only_recovers_checked_model(db, make_project, make_request):
    from datetime import timedelta

    from aegisflow.orchestration.claim_route import recovered_accounts
    from tests.orchestration.test_claim_route import account as add_account

    p = make_project("pairs")
    r = make_request(p)
    a = add_account(db)
    stage_id = next(iter(REGISTRY.stages))
    db.execute(
        insert(t.logical_step_account).values(
            project_id=p, request_id=r, step_index=0, stage_id=stage_id, pinned_cli="claude"
        )
    )
    for model in (None, "cheap", "strong"):
        db.execute(
            insert(t.logical_step_account_tried).values(
                project_id=p, request_id=r, step_index=0, round_no=1, account_id=a, model=model, tried_at=NOW
            )
        )
    loaded = s.load_step(db, p, r, 0, 0)
    assert loaded.tried == (a,)
    assert set(loaded.tried_pairs) == {(a, "cheap"), (a, "strong")}
    from sqlalchemy import update

    db.execute(
        update(t.runtime_account_model)
        .where(t.runtime_account_model.c.account_id == a, t.runtime_account_model.c.model == "cheap")
        .values(source="check", checked_at=NOW + timedelta(minutes=1))
    )
    recovered = recovered_accounts(db, SimpleNamespace(project_id=p, id=r), SimpleNamespace(step_index=0), 0)
    assert recovered == {(a, "cheap")}


@pytest.mark.parametrize(
    "kind,expected_models",
    [
        ("model_not_allowed", ("strong", "cheap")),
        ("quota", ("strong",)),
        ("auth", ("strong",)),
    ],
)
def test_runtime_refusal_marks_pair_or_whole_account(engine, db, model_case, kind, expected_models):
    from sqlalchemy import select

    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile
    from tests.orchestration.test_quota_wait import Adapter, run

    profile(engine, "claude")
    case = model_case()
    from tests.orchestration.conftest import REGISTRY

    role = REGISTRY.stages[case[2].stage_id].role
    with engine.begin() as conn:
        identity = add_account(conn)
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item=role,
                level="",
                revision=1,
                changed_by="owner",
                choices=[{"account_id": identity, "model": model} for model in ("strong", "cheap")],
            )
        )
    adapter = Adapter(engine, kind)
    run(engine, case, adapter)
    run(engine, case, adapter)
    assert tuple(item.route.model for item in adapter.seen) == expected_models
    with engine.connect() as conn:
        marks = conn.execute(
            select(t.logical_step_account_tried.c.account_id, t.logical_step_account_tried.c.model)
        ).all()
        assert set(marks) == (
            {(identity, model) for model in expected_models}
            if kind == "model_not_allowed"
            else {(identity, None)}
        )


def test_pick_only_uses_automatic_model(db):
    from aegisflow.ask_manager.provider import pick
    from tests.orchestration.test_claim_route import account as add_account

    identity = add_account(db, kind="api_key")
    db.execute(
        insert(t.automatic_model).values(
            cli="claude", tier="strong", model="strong", revision=1, changed_by="owner"
        )
    )
    result = pick(db, "strong", {"claude": {"strong": "missing"}}, NOW)
    assert isinstance(result, s.Account)
    assert (result.id, result.model) == (identity, "strong")


@pytest.mark.parametrize("state,reason", [("quota", "quota"), ("off", "account_disabled")])
def test_wait_and_refusal_decisions_store_assignment(engine, db, run_seed, state, reason):
    from datetime import timedelta

    from sqlalchemy import func, select, update

    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile, routed

    profile(engine, "claude")
    p, _, run = run_seed()
    stage, step_index = expanded_stage("planner")
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == run).values(stage_id=stage, step_index=step_index)
        )
        identity = add_account(
            conn,
            enabled=state != "off",
            quota_exhausted_at=NOW if state == "quota" else None,
            next_try_at=NOW + timedelta(days=365) if state == "quota" else None,
        )
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item="planner",
                level="",
                revision=1,
                changed_by="owner",
                choices=[{"account_id": identity, "model": "strong"}],
            )
        )
        result = routed(conn, p, run)
        assert isinstance(result, NotClaimed) and result.reason == reason
        if state == "quota":
            for _ in range(2):
                conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(not_before=None))
                again = routed(conn, p, run)
                assert isinstance(again, NotClaimed) and again.reason == reason
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(t.manager_decision)
                    .where(t.manager_decision.c.stage_run_id == run, t.manager_decision.c.cause == "route")
                )
                == 1
            )
        decision = conn.execute(
            select(t.manager_decision).where(
                t.manager_decision.c.stage_run_id == run, t.manager_decision.c.cause == "route"
            )
        ).one()
        assert decision.after["assignment"] == "role" and decision.after["assignment_version"] is not None
        assert decision.code == reason
        if state == "quota":
            from aegisflow.orchestration.claim_route import decision as record

            request = conn.execute(select(t.request)).one()
            stage_run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()
            assert decision.after["allowed"] is False
            recorded = {k: v for k, v in decision.after.items() if k not in ("rule_version", "allowed")}
            wait = s.Wait.model_validate(recorded)
            for index, changes in enumerate(
                (
                    {"assignment_version": "changed"},
                    {"account_id": "another"},
                    {"reason": "busy"},
                ),
                1,
            ):
                wait = wait.model_copy(update=changes)
                record(conn, request, stage_run, wait, decision.at + timedelta(seconds=index), 3)
                record(conn, request, stage_run, wait, decision.at + timedelta(seconds=index), 3)
                assert (
                    conn.scalar(
                        select(func.count())
                        .select_from(t.manager_decision)
                        .where(
                            t.manager_decision.c.stage_run_id == run, t.manager_decision.c.cause == "route"
                        )
                    )
                    == index + 1
                )


@pytest.mark.parametrize(
    "risk,repair,expected",
    [("low", False, "normal"), ("high", False, "hard"), (None, False, "hard"), ("low", True, "hard")],
)
def test_developer_rows_and_switch_off(risk, repair, expected):
    from tests.orchestration.conftest import REGISTRY

    assert REGISTRY.route_rules is not None
    rows = tuple(
        s.Assignment(
            scope="role",
            item="developer",
            level="normal" if level == "normal" else "hard",
            choices=((identity, "model"),),
            revision=1,
        )
        for level, identity in (("normal", "a"), ("hard", "b"))
    )
    facts = s.Facts(accounts=(account("a", "claude"), account("b", "codex")), assignments=rows)
    args = (
        REGISTRY.route_rules,
        SimpleNamespace(role="developer"),
        risk,
        repair,
        frozenset(("claude", "codex")),
        frozenset(("claude", "codex")),
        None,
        {},
        NOW,
    )
    result = s.select_route(facts, s.Step(), *args)
    assert isinstance(result, s.Chosen) and result.account_id == ("a" if expected == "normal" else "b")
    pinned = facts.model_copy(
        update={
            "auto_switch": (("claude", False),),
            "accounts": (account("a", "claude", quota_exhausted_at=NOW), account("c", "claude")),
            "assignments": (
                s.Assignment(
                    scope="role",
                    item="developer",
                    level=expected,
                    choices=(("a", "model"), ("c", "model")),
                    revision=2,
                ),
            ),
        }
    )
    waiting = s.select_route(pinned, s.Step(cli="claude", account_id="a"), *args)
    assert isinstance(waiting, s.Wait) and waiting.account_id == "a"


def test_runtime_views_share_assignment_facts_and_hide_removed_account_cli():
    from pathlib import Path

    from aegisflow.api.runtime_views import real_route, role_views
    from aegisflow.settings import Settings
    from tests.orchestration.conftest import REGISTRY

    stage_id = next(name for name, stage in REGISTRY.stages.items() if stage.role == "reviewer")
    rows = (
        s.Assignment(
            scope="role",
            item="reviewer",
            level="",
            choices=(("removed", "model"), ("a", "model")),
            revision=1,
        ),
        s.Assignment(scope="stage", item=stage_id, level="", choices=(("b", "model"),), revision=1),
    )
    facts = s.Facts(accounts=(account("a", "claude"), account("b", "codex")), assignments=rows)
    accounts = tuple(SimpleNamespace(id=a.id, label="Fake", status="active") for a in facts.accounts)
    settings = Settings(database_url="test", data_dir=Path("/tmp"))
    allowed = frozenset(("claude", "codex"))
    stage = real_route(facts, REGISTRY, stage_id, settings, accounts, allowed, NOW)
    assert stage.account is not None and (stage.account.id, stage.model) == ("b", "model")
    roles = role_views(facts, REGISTRY, settings, accounts, allowed, NOW)
    role = next(r for r in roles if r.role == "reviewer")
    assert role.choices[0].account is not None and role.choices[0].account.id == "a"
    assert (role.choices[0].skipped[0].cli, role.choices[0].skipped[0].code) == (None, "no_account")


def test_renewal_recovers_only_old_epoch_pair(engine, db, model_case):
    from sqlalchemy import select, update

    from aegisflow.orchestration.claim_route import renewed_accounts
    from tests.orchestration.conftest import REGISTRY
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile
    from tests.orchestration.test_quota_wait import Adapter, run

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        identity = add_account(conn)
        conn.execute(
            insert(t.assignment).values(
                scope="role",
                item=REGISTRY.stages[case[2].stage_id].role,
                level="",
                revision=1,
                changed_by="owner",
                choices=[{"account_id": identity, "model": model} for model in ("strong", "cheap")],
            )
        )
    adapter = Adapter(engine, "model_not_allowed")
    run(engine, case, adapter)
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == identity).values(epoch=2))
    run(engine, case, adapter)
    assert tuple(item.route.model for item in adapter.seen) == ("strong", "cheap")
    with engine.connect() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == case[1])).one()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == case[2].id)).one()
        assert renewed_accounts(conn, request, stage, 0) == {(identity, "strong")}


def test_available_outcome_recovers_only_its_model_and_account_mark(engine, db, model_case):
    from datetime import timedelta

    from sqlalchemy import select

    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.claim_route import recovered_accounts
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile, routed

    profile(engine, "claude")
    p, request_id, run, _ = model_case()
    with engine.begin() as conn:
        identity = add_account(conn)
        lease = routed(conn, p, run.id)
        assert isinstance(lease, Lease)
        step = conn.execute(select(t.logical_step_account)).one()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        for model in (None, "cheap", "strong"):
            conn.execute(
                insert(t.logical_step_account_tried).values(
                    project_id=p,
                    request_id=request_id,
                    plan_version=step.plan_version,
                    step_index=step.step_index,
                    round_no=step.round_no,
                    account_id=identity,
                    model=model,
                    tried_at=NOW,
                )
            )
        conn.execute(
            insert(t.attempt_quota_outcome).values(
                project_id=p,
                attempt_id=lease.attempt_id,
                generation=lease.generation,
                kind="available",
                source_code="available",
                account_id=identity,
                account_epoch=1,
                recorded_at=NOW + timedelta(seconds=1),
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert recovered_accounts(conn, request, run, step.plan_version) == {
            (identity, None),
            (identity, attempt.model),
        }


def test_subscription_seen_after_account_locks_still_blocks_automatic_api(
    engine, db, model_case, monkeypatch
):
    from aegisflow.orchestration import claim_route
    from aegisflow.orchestration.claim import NotClaimed
    from tests.orchestration.test_claim_route import account as add_account
    from tests.orchestration.test_claim_route import profile, routed

    profile(engine, "claude")
    p, _, run, _ = model_case()
    with engine.begin() as conn:
        add_account(conn, kind="api_key")
    original = claim_route.load_facts

    def load_after_subscription(conn, at):
        with engine.begin() as other:
            add_account(other, kind="claude_login", position=1)
        return original(conn, at)

    monkeypatch.setattr(claim_route, "load_facts", load_after_subscription)
    with engine.begin() as conn:
        result = routed(conn, p, run.id)
        assert isinstance(result, NotClaimed) and result.reason == "api_key_not_automatic"


def test_pinned_assignment_without_cli():
    result = choose(
        (account("b", "codex"),), choices=(("b", "model"),), step=s.Step(cli="claude", account_id="a")
    )
    assert isinstance(result, s.Refused) and result.reason == "assignment_without_cli"
