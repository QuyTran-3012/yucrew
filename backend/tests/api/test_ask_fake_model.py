import json
import socket
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import insert

from aegisflow.ask_manager.instructions import TEXT
from aegisflow.ask_manager.payload import Message
from aegisflow.ask_manager.provider import Answered, Refused, call
from aegisflow.ask_manager.provider import Picked as Account
from aegisflow.db import tables as t
from aegisflow.testing.provider import fake_provider


def test_ask_fake_protocol(engine, db, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "aegisflow.ask_manager.provider.read_credential", lambda *a: ("test-" + "key-good").encode()
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="fake",
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                credential_version="v",
            )
        )
    account = Account(id="fake", cli="claude", position=0, epoch=1, model="light-model")
    with fake_provider(tmp_path) as (port, trust):

        def ask(content):
            return call(
                engine,
                tmp_path,
                account,
                (Message(role="system", content=TEXT), Message(role="user", content=content)),
                output_tokens=100,
                call_id=uuid4().hex,
                still_mine=lambda: True,
                now=datetime.now(UTC),
                trust=trust,
                resolver=lambda *_a, **_kw: socket.getaddrinfo("127.0.0.1", port, type=socket.SOCK_STREAM),
            )

        first = ask('Question: BEGIN abc\n"cost"\nEND abc')
        assert isinstance(first, Answered)
        assert json.loads(first.text)["call"][0]["name"] == "cost_summary"
        other = ask('Question: BEGIN abc\n"list my requests"\nEND abc')
        assert isinstance(other, Answered)
        assert json.loads(other.text)["call"][0]["name"] == "list_requests"
        final = ask('Question: BEGIN abc\n"cost"\nEND abc\n{"data":{"name":"cost_summary"},"refs":["S3"]}')
        assert isinstance(final, Answered)
        blocks = json.loads(final.text)["blocks"]
        assert blocks[0]["refs"] == ["S3"]
        assert {b["kind"] for b in blocks} == {"finding", "maybe", "table", "open"}
        draft = ask('Question: BEGIN abc\n"draft a prompt"\nEND abc')
        assert isinstance(draft, Answered)
        assert {b["kind"] for b in json.loads(draft.text)["blocks"]} == {"draft", "finding"}
        quota = ask('Question: BEGIN abc\n"[quota]"\nEND abc')
        assert isinstance(quota, Refused) and quota.code == "quota"
        assert first.usage.provider_call_id != final.usage.provider_call_id
        assert first.usage.input_total == 100 and first.usage.output_total == 20


def test_account_check_keeps_its_existing_answer(engine, db, tmp_path):
    from aegisflow.runtime import accounts
    from aegisflow.runtime.account_cycle import AccountCycle
    from aegisflow.testing.worker import provider_checks

    cycle = AccountCycle(engine, tmp_path)
    cycle()
    owner = uuid4().hex
    with provider_checks(tmp_path):
        with engine.begin() as conn:
            conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
            draft = accounts.create_draft(
                conn,
                owner,
                accounts.AccountForm(
                    provider="anthropic",
                    kind="api_key",
                    label="Fake",
                    models=("light-model", "strong-model"),
                ),
                "test-" + "key-good-" + uuid4().hex,
            )
        assert cycle()
        with engine.connect() as conn:
            checked = accounts.read_draft(conn, owner, draft["id"])
        assert checked["result_code"] == "ok"
