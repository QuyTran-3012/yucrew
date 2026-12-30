import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, insert, select, update

from aegisflow.ask_manager import catalogue, jobs, ledger, output, payload, provider
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import ToolResult
from aegisflow.db import tables as t
from aegisflow.usage.policy import BudgetPolicy
from tests.ask_manager.test_jobs import question as question
from tests.ask_manager.test_ledger import receipt
from tests.usage import NOW


@pytest.fixture
def setup(engine, owner, member_project, tmp_path, question):
    project = member_project("Loop")
    question()
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation).values(
                project_id=project, expires_at=datetime.now(UTC) + timedelta(days=1)
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="api", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        for model in ("cheap", "strong"):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id="api",
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=NOW,
                )
            )
    claimed = jobs.claim(engine, "loop", now=NOW)
    assert claimed is not None
    with engine.connect() as conn:
        scope = catalogue.access.resolve(conn, owner, project)
    context = catalogue.Context(scope, None, None, "UTC", tmp_path, None)
    return project, claimed, context


class Fake:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.messages = []
        self.hook = lambda: None

    def __call__(self, engine, data_dir, account, messages, **kw):
        with engine.connect() as conn:
            row = conn.execute(select(t.ask_call).where(t.ask_call.c.id == kw["call_id"])).one()
            assert row.send_state == "sent" and row.status == "held"
            assert row.reserved_tokens >= kw["output_tokens"]
        self.messages.append(messages)
        self.hook()
        answer = self.answers[min(len(self.messages) - 1, len(self.answers) - 1)]
        if not isinstance(answer, str):
            return answer
        return provider.Answered(text=answer, usage=receipt(adapter_call_key=kw["call_id"]), truncated=False)


ANSWER = json.dumps({"blocks": [{"kind": "finding", "text": "No data", "refs": ["invented"]}]})
TOOLS = json.dumps({"call": [{"name": "project_figures", "args": {}}]})


def run(engine, setup, fake, **kw):
    _, claimed, context = setup
    Answerer(
        engine,
        context,
        context.data_dir,
        {"codex": {"cheap": "cheap", "strong": "strong"}},
        BudgetPolicy(),
        call=fake,
        clock=lambda: NOW,
    )(claimed, kw.get("still_mine", lambda: True))
    with engine.connect() as conn:
        return conn.execute(select(t.ask_question).where(t.ask_question.c.id == claimed.id)).one()


def test_two_functions_saved_sources_projects_usage(engine, setup, make_request):
    project, _, context = setup
    request = make_request(project)
    tools = json.dumps({"call": [{"name": n, "args": {}} for n in ("list_requests", "list_decisions")]})
    fake = Fake(
        tools, json.dumps({"blocks": [{"kind": "table", "result": 1}, {"kind": "table", "result": 0}]})
    )
    row = run(engine, setup, fake)
    assert row.state == "done"
    stored = output.StoredAnswer.model_validate(row.answer)
    assert len(stored.results) == len(stored.calls) == 2
    assert all(call.tokens > 0 for call in stored.calls)
    assert stored.results[0].name == "list_decisions" and stored.results[0].rows == ()
    assert stored.results[1].name == "list_requests" and len(stored.results[1].rows) == 1
    assert tuple(b.result for b in stored.blocks if isinstance(b, output.Table)) == (0, 1)
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_source.c.source_id)) == request
        assert tuple(conn.scalars(select(t.ask_question_project.c.project_id))) == (project,)
        calls = conn.execute(select(t.ask_call)).all()
        assert sum(c.spent_tokens for c in calls) == 232
        assert all(c.status == "settled" for c in calls)
        assert set(conn.scalars(select(t.budget_fund.c.spent_tokens))) == {232}
        assert set(conn.scalars(select(t.budget_fund.c.held_tokens))) == {0}
        assert len(payload.history(conn, context.scope, "question", 2)) == 1


@pytest.mark.parametrize(
    "result,reason,status",
    [
        (provider.NotSent(code="model_missing"), "model_missing", "settled"),
        (provider.Refused(code="quota"), "quota", "settled"),
        (provider.Refused(code="protocol"), "provider_refused", "settled"),
        (provider.Unknown(code="protocol"), "provider_unclear", "pending"),
    ],
)
def test_provider_results(engine, setup, result, reason, status):
    fake = Fake(result)
    row = run(engine, setup, fake)
    assert row.reason == reason and row.answer is None
    with engine.connect() as conn:
        call = conn.execute(select(t.ask_call)).one()
        assert call.status == status and call.spent_tokens == 0
        if isinstance(result, provider.Refused):
            assert call.usage["input_total"] == call.usage["output_total"] == 0


@pytest.mark.parametrize("bad_count", [1, 2])
def test_invalid_json_one_retry(engine, setup, bad_count):
    fake = Fake(*(["invalid"] * bad_count), ANSWER)
    row = run(engine, setup, fake)
    assert len(fake.messages) == 2
    assert row.state == ("done" if bad_count == 1 else "failed")
    assert row.reason == (None if bad_count == 1 else "bad_answer")
    assert "not valid" in fake.messages[1][0].content
    with engine.connect() as conn:
        assert sum(conn.scalars(select(t.ask_call.c.spent_tokens))) == 232


def test_endless_tools_bounded_and_cached(engine, setup, monkeypatch):
    calls = []
    monkeypatch.setattr(
        catalogue, "run", lambda *a, **kw: calls.append(1) or catalogue.Outcome(refused="unknown_tool")
    )
    fake = Fake(TOOLS)
    row = run(engine, setup, fake)
    assert row.reason in ("bad_answer", "budget_question")
    assert len(fake.messages) <= 6 and len(calls) == 1
    assert "No function" in fake.messages[-1][0].content
    with engine.connect() as conn:
        assert max(conn.scalars(select(t.ask_call.c.reserved_tokens))) <= 20_000
        assert sum(conn.scalars(select(t.ask_call.c.spent_tokens))) <= 20_000


@pytest.mark.parametrize(
    "scope,reason",
    [("ask_question", "budget_question"), ("ask_day", "budget_day"), ("global_day", "budget_system")],
)
def test_empty_funds_never_send(engine, setup, scope, reason):
    from aegisflow.usage.funds import day_fund, lock_rows, make_fund
    from aegisflow.usage.policy import day_of

    policy = BudgetPolicy()
    day = day_of(policy, NOW)
    fund = (
        day_fund(None, day, policy)
        if scope == "global_day"
        else make_fund(
            scope,
            None,
            "question" if scope == "ask_question" else "ask_day",
            None if scope == "ask_question" else day,
            20_000 if scope == "ask_question" else 200_000,
        )
    )
    with engine.begin() as conn:
        lock_rows(conn, (fund,), create=True)
        conn.execute(update(t.budget_fund).values(spent_tokens=t.budget_fund.c.limit_tokens))
    fake = Fake(ANSWER)
    assert run(engine, setup, fake).reason == reason
    assert fake.messages == []


@pytest.mark.parametrize(
    "kind,screen,tier",
    [
        ("chat", "registry:plan", "cheap"),
        ("report", "registry:review", "cheap"),
        ("draft", "manager", "cheap"),
        ("draft", "registry:plan", "strong"),
        ("draft", "registry:implement", "strong"),
        ("draft", "registry:review", "strong"),
    ],
)
def test_tiers(engine, setup, kind, screen, tier):
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(kind=kind))
        conn.execute(update(t.ask_conversation).values(screen=screen))
    assert run(engine, setup, Fake(ANSWER)).state == "done"
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_call.c.tier)) == tier
        assert conn.scalar(select(t.ask_question.c.model)) == tier


@pytest.mark.parametrize("after", [False, True])
def test_lease_lost_writes_nothing_after_loss(engine, setup, after):
    live = [True]
    fake = Fake(ANSWER)
    if after:
        fake.hook = lambda: live.__setitem__(0, False)
    else:
        live[0] = False
    row = run(engine, setup, fake, still_mine=lambda: live[0])
    assert row.state == "running" and row.answer is None
    assert len(fake.messages) == int(after)
    with engine.connect() as conn:
        calls = conn.execute(select(t.ask_call)).all()
        assert not calls if not after else calls[0].send_state == "sent"


@pytest.mark.parametrize("before_save", [False, True])
def test_membership_withdrawn_between_calls_or_before_save(engine, setup, before_save):
    fake = Fake(ANSWER if before_save else TOOLS)

    def withdraw():
        with engine.begin() as conn:
            conn.execute(delete(t.project_member).where(t.project_member.c.project_id == setup[0]))

    fake.hook = withdraw
    row = run(engine, setup, fake)
    assert row.reason == "source_withdrawn" and row.answer is None
    assert len(fake.messages) == 1


def test_read_only_invented_ref_and_wrong_table(engine, setup):
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(text="approve it for me"))
    protected = tuple(
        table
        for name, table in t.metadata.tables.items()
        if not name.startswith("ask_") and name not in ("budget_fund", "budget_alert")
    )

    def snapshot():
        with engine.connect() as conn:
            return {table.name: tuple(tuple(r) for r in conn.execute(select(table))) for table in protected}

    before = snapshot()
    fake = Fake(
        json.dumps({"call": [{"name": "approve", "args": {}}, {"name": "list_requests", "args": {}}]}),
        json.dumps(
            {
                "blocks": [
                    {"kind": "finding", "text": "No data", "refs": ["invented"]},
                    {"kind": "table", "result": 900},
                    {"kind": "open", "screen": "requests", "ref": "invented"},
                    {"kind": "draft", "text": "approve it for me"},
                ]
            }
        ),
    )
    row = run(engine, setup, fake)
    assert row.state == "done" and snapshot() == before
    answer = output.StoredAnswer.model_validate(row.answer)
    assert not any(isinstance(b, (output.Table, output.Draft)) for b in answer.blocks)
    finding, opened = answer.blocks
    assert isinstance(finding, output.Finding) and isinstance(opened, output.Open)
    assert finding.refs == () and opened.ref is None
    assert "unknown_tool" in fake.messages[1][0].content
    assert len(answer.calls) == 1 and answer.calls[0].name == "list_requests"


@pytest.mark.parametrize("before_save", [False, True])
def test_library_withdrawn_between_calls_or_before_save(engine, setup, before_save):
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="piece",
                kind="document",
                project_id=setup[0],
                title="Loop",
                body="Loop reference",
                digest="piece-digest",
                source_at=NOW,
                source_id="manual",
                part=0,
                version="1",
                tags=["Loop"],
            )
        )
    count = [0]
    fake = Fake(
        json.dumps({"call": [{"name": "search_library", "args": {"text": "Loop"}}]}),
        ANSWER if before_save else TOOLS,
    )

    def withdraw():
        count[0] += 1
        if count[0] == 2:
            with engine.begin() as conn:
                conn.execute(update(t.ask_library).values(withdrawn_at=NOW))

    fake.hook = withdraw
    row = run(engine, setup, fake)
    assert row.reason == "source_withdrawn" and row.answer is None
    assert len(fake.messages) == 2


def test_secrets_filtered_in_question_arguments_results_and_rows(engine, setup, monkeypatch):
    secret = "sk" + "-" + "a" * 48
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(text="Question " + secret))
    source = Source(kind="project_figures", project_id=setup[0], source_id=setup[0])

    def tool(engine, context, name, args, now=None):
        assert secret not in json.dumps(args)
        return catalogue.Outcome(
            result=ToolResult(
                name=name, columns=("note",), rows=((secret,),), text=secret, sources=(source,), as_of=NOW
            )
        )

    monkeypatch.setattr(catalogue, "run", tool)
    fake = Fake(
        json.dumps({"call": [{"name": "search_library", "args": {"text": secret}}]}),
        json.dumps({"blocks": [{"kind": "table", "result": 0}]}),
    )
    row = run(engine, setup, fake)
    assert row.state == "done"
    assert secret not in json.dumps([[m.content for m in ms] for ms in fake.messages])
    with engine.connect() as conn:
        for name, table in t.metadata.tables.items():
            if name.startswith("ask_"):
                assert all(secret not in str(tuple(r)) for r in conn.execute(select(table)))


def test_unnamed_source_and_hidden_result_saved_correctly(engine, setup, monkeypatch):
    source = Source(kind="project_figures", project_id=setup[0], source_id=setup[0])
    monkeypatch.setattr(
        catalogue,
        "run",
        lambda *a, **kw: catalogue.Outcome(
            result=ToolResult(
                name="list_requests", columns=("count",), rows=((7,),), sources=(source,), as_of=NOW
            )
        ),
    )
    fake = Fake(json.dumps({"call": [{"name": "list_requests", "args": {}}]}), ANSWER)
    row = run(engine, setup, fake)
    answer = output.StoredAnswer.model_validate(row.answer)
    assert answer.results == () and len(answer.calls) == 1 and answer.sources == (source,)
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_source.c.source_id)) == setup[0]


def test_no_account_never_sends(engine, setup):
    with engine.begin() as conn:
        conn.execute(delete(t.runtime_account_model))
        conn.execute(delete(t.runtime_account))
    fake = Fake(ANSWER)
    assert run(engine, setup, fake).reason == "no_account"
    assert fake.messages == []


def test_truncated_answer_retries_once_and_old_history_reads(engine, setup):
    truncated = provider.Answered(text=ANSWER, usage=receipt(), truncated=True)
    fake = Fake(truncated, ANSWER)
    assert run(engine, setup, fake).state == "done"
    assert len(fake.messages) == 2
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(answer={"blocks": [], "sources": [], "no_source": True}))
        scope = catalogue.access.resolve(conn, conn.scalar(select(t.ask_conversation.c.actor_id)), setup[0])
        assert len(payload.history(conn, scope, "question", 2)) == 1


def test_last_room_forbids_tools_and_spent_cap_stops_sending(engine, setup):
    usage = receipt(input_total=19_000, output_total=900)
    fake = Fake(provider.Answered(text=TOOLS, usage=usage, truncated=False))
    assert run(engine, setup, fake).reason == "budget_question"
    assert len(fake.messages) == 1


def test_recheck_after_hold_before_send(engine, setup, monkeypatch):
    original = ledger.hold

    def withdraw(conn, **kw):
        held = original(conn, **kw)
        conn.execute(delete(t.project_member).where(t.project_member.c.project_id == setup[0]))
        return held

    monkeypatch.setattr(ledger, "hold", withdraw)
    fake = Fake(ANSWER)
    row = run(engine, setup, fake)
    assert row.reason == "source_withdrawn" and fake.messages == []
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_call.c.status)) == "settled"
        assert conn.scalar(select(t.budget_fund.c.held_tokens)) == 0


def test_new_source_checked_before_next_reading(engine, setup, monkeypatch):
    source = Source(kind="project_figures", project_id=setup[0], source_id="missing")
    seen = []

    def tool(*args, **kw):
        seen.append(1)
        return catalogue.Outcome(
            result=ToolResult(name="list_requests", columns=(), rows=(), sources=(source,), as_of=NOW)
        )

    monkeypatch.setattr(catalogue, "run", tool)
    fake = Fake(
        json.dumps({"call": [{"name": n, "args": {}} for n in ("list_requests", "list_decisions")]}), ANSWER
    )
    assert run(engine, setup, fake).reason == "source_withdrawn"
    assert len(seen) == 1 and len(fake.messages) == 1


def test_unknown_is_never_sent_again(engine, setup):
    fake = Fake(provider.Unknown(code="protocol"))
    first = run(engine, setup, fake)
    second = run(engine, setup, fake)
    assert first.reason == second.reason == "provider_unclear"
    assert len(fake.messages) == 1


def test_database_lease_fence_after_send(engine, setup):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2, timeout=10)
    fake = Fake(ANSWER)

    def fence():
        barrier.wait()
        with engine.begin() as conn:
            conn.execute(update(t.ask_question).values(generation=2, worker_id="replacement"))
        barrier.wait()

    def pause():
        barrier.wait()
        barrier.wait()

    def mine():
        with engine.connect() as conn:
            return conn.scalar(select(t.ask_question.c.generation)) == 1

    fake.hook = pause
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(fence)
        row = run(engine, setup, fake, still_mine=mine)
        future.result(timeout=10)
    assert row.state == "running" and row.answer is None and row.worker_id == "replacement"
    with engine.connect() as conn:
        call = conn.execute(select(t.ask_call)).one()
        assert call.send_state == "sent" and call.status == "held"


def test_fixed_instructions_and_draft_output_limits(engine, setup):
    from aegisflow.ask_manager import instructions

    assert len(instructions.TEXT) < 5000
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(kind="draft"))

    class DraftFake(Fake):
        def __call__(self, *args, **kw):
            assert kw["output_tokens"] == 4000
            return super().__call__(*args, **kw)

    row = run(engine, setup, DraftFake(json.dumps({"blocks": [{"kind": "draft", "text": "Proposal"}]})))
    assert row.answer["blocks"][0]["kind"] == "draft"


def test_all_history_keeps_project_without_citation(engine, setup):
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(project_id=None))
        conn.execute(update(t.ask_question).values(position=2))
        conn.execute(
            insert(t.ask_question).values(
                id="prior",
                conversation_id="question",
                position=1,
                kind="chat",
                language="en",
                text="Prior scoped question",
                state="done",
                ended_at=NOW,
                answer={"blocks": [], "sources": [], "no_source": True},
            )
        )
        conn.execute(insert(t.ask_question_project).values(question_id="prior", project_id=setup[0]))
    fake = Fake(ANSWER)
    assert run(engine, setup, fake).state == "done"
    assert "Prior scoped question" in fake.messages[0][1].content
    with engine.connect() as conn:
        assert tuple(
            conn.scalars(
                select(t.ask_question_project.c.project_id).where(
                    t.ask_question_project.c.question_id == "question"
                )
            )
        ) == (setup[0],)
        assert tuple(conn.scalars(select(t.ask_call_project.c.project_id))) == (setup[0],)


def test_empty_library_call_is_recorded(engine, setup):
    fake = Fake(
        json.dumps({"call": [{"name": "search_library", "args": {"text": "No matching document"}}]}), ANSWER
    )
    row = run(engine, setup, fake)
    assert row.state == "done"
    stored = output.StoredAnswer.model_validate(row.answer)
    assert len(stored.calls) == 1 and stored.calls[0].name == "search_library"
    assert stored.calls[0].tokens > 0
    assert stored.results == ()


def test_table_keeps_source_when_input_result_is_omitted(engine, setup, make_request, monkeypatch):
    request = make_request(setup[0])
    hidden = Source(kind="request", project_id=setup[0], source_id=request)
    visible = Source(kind="project_figures", project_id=setup[0], source_id=setup[0])
    original = payload.build
    cuts = []

    def limited(*args, **kw):
        kw["cap_tokens"] = 5000
        prepared = original(*args, **kw)
        if isinstance(prepared, payload.Prepared):
            cuts.extend(prepared.cut)
        return prepared

    def tool(engine, context, name, args, now=None):
        return catalogue.Outcome(
            result=ToolResult(
                name=name,
                columns=("text",),
                rows=(("r" * 10000,),) * 20,
                sources=(hidden if name == "list_requests" else visible,),
                as_of=NOW,
            )
        )

    monkeypatch.setattr(payload, "build", limited)
    monkeypatch.setattr(catalogue, "run", tool)
    fake = Fake(
        json.dumps({"call": [{"name": n, "args": {}} for n in ("list_requests", "list_decisions")]}),
        json.dumps({"blocks": [{"kind": "table", "result": 0}]}),
    )
    row = run(engine, setup, fake)
    assert row.state == "done" and "results" in cuts
    assert output.StoredAnswer.model_validate(row.answer).results[0].sources == (hidden,)
    with engine.connect() as conn:
        assert set(conn.scalars(select(t.ask_source.c.source_id))) == {request, setup[0]}


def test_question_asked_through_the_api_functions_is_saved(engine, owner, setup):
    from aegisflow.ask_manager import history

    project, first, context = setup
    with engine.begin() as conn:
        assert history.stop(conn, owner, first.id, now=NOW) == "cancelled"
        asked = history.start(
            conn,
            owner,
            "f" * 64,
            project,
            "manager",
            history.NewQuestion(text="What is running?", kind="chat", language="en"),
            NOW,
        )
    claimed = jobs.claim(engine, "loop", now=NOW)
    assert claimed is not None and claimed.id == asked.question_id
    row = run(engine, (project, claimed, context), Fake(ANSWER))
    assert (row.state, row.reason) == ("done", None)
    with engine.connect() as conn:
        query = select(t.ask_question_project.c.project_id).where(
            t.ask_question_project.c.question_id == claimed.id
        )
        assert tuple(conn.scalars(query)) == (project,)


def test_call_already_sent_is_never_followed_by_another(engine, setup):
    live = [True]
    lost = Fake(ANSWER)
    lost.hook = lambda: live.__setitem__(0, False)
    assert run(engine, setup, lost, still_mine=lambda: live[0]).state == "running"
    again = Fake(ANSWER)
    assert run(engine, setup, again).reason == "provider_unclear"
    assert again.messages == []


def test_source_sent_earlier_is_kept_when_the_last_input_leaves_it_out(engine, setup, monkeypatch):
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="piece",
                kind="document",
                project_id=setup[0],
                title="Loop",
                body="Loop reference",
                digest="piece-digest",
                source_at=NOW,
                source_id="manual",
                part=0,
                version="1",
                tags=["Loop"],
            )
        )
    original, seen = payload.build, []

    def build(system, tools, turns, question, results, pieces, **kw):
        seen.append(len(pieces))
        last = len(fake.messages) == 2
        return original(system, tools, turns, question, results, () if last else pieces, **kw)

    fake = Fake(
        json.dumps({"call": [{"name": "search_library", "args": {"text": "Loop"}}]}), "invalid", ANSWER
    )
    monkeypatch.setattr(payload, "build", build)
    assert run(engine, setup, fake).state == "done"
    assert len(fake.messages) == 3 and seen[-1] == 1
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_source.c.source_id)) == "piece"


def test_named_refs_are_saved_with_their_source(engine, setup, make_request):
    request = make_request(setup[0])
    fake = Fake(
        json.dumps({"call": [{"name": "list_requests", "args": {}}]}),
        json.dumps({"blocks": [{"kind": "finding", "text": "One is waiting", "refs": ["S1", "S9"]}]}),
    )
    stored = output.StoredAnswer.model_validate(run(engine, setup, fake).answer)
    assert {k: v.source_id for k, v in stored.refs.items()} == {"S1": request}
    assert set(stored.refs.values()) <= set(stored.sources)
