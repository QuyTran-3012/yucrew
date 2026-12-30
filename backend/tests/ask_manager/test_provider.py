import io
import json
import socket
from datetime import timedelta
from uuid import uuid4

import pytest

from aegisflow.runtime.provider_egress import Egress, EgressError, Origin


@pytest.fixture(autouse=True)
def block_non_loopback_connect(monkeypatch):
    original = socket.socket.connect

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise AssertionError("external connect")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


def call_fake(callable_call, server, ca, **kwargs):
    from aegisflow.runtime.provider_egress import Trust

    def resolver(host, port, *args, **options):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    return callable_call(
        trust=Trust(addresses=("127.0.0.1",), ca_file=str(ca)),
        resolver=resolver,
        **kwargs,
    )


def test_egress_error_defaults_to_sent():
    assert EgressError("protocol").sent is True


def test_address_refused_before_sending():
    def resolver(host, port, *args, **kwargs):
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    egress = Egress(
        Origin("https://provider.test/v1"),
        "fake-" + uuid4().hex,
        "bearer",
        (("POST", "/v1/responses"),),
        resolver=resolver,
    )
    with pytest.raises(EgressError) as error:
        egress.request("POST", "/v1/responses", body=io.BytesIO(b""), length=0)
    assert error.value.code == "address_refused"
    assert error.value.sent is False


def test_pick_subscription_before_api_key_by_position_and_tier(engine, db):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        for identity, kind, position in (
            ("subscription", "claude_login", 0),
            ("second", "api_key", 2),
            ("first", "api_key", 1),
        ):
            conn.execute(
                insert(t.runtime_account).values(
                    id=identity,
                    provider="anthropic",
                    label="Fake",
                    status="active",
                    kind=kind,
                    position=position,
                )
            )
            for model in ("cheap", "strong"):
                conn.execute(
                    insert(t.runtime_account_model).values(
                        allowed=True,
                        account_id=identity,
                        model=model,
                        status="available",
                        source="fake",
                        checked_at=NOW,
                    )
                )
        for tier in ("cheap", "strong"):
            selected = pick(conn, tier, {"claude": {tier: tier}}, NOW)
            assert isinstance(selected, Account)
            assert selected.id == "subscription"


@pytest.mark.parametrize("provider,cli", [("anthropic", "claude"), ("openai", "codex")])
def test_call_sends_one_request_and_records_usage(engine, db, tmp_path, monkeypatch, provider, cli):
    import json

    from sqlalchemy import insert

    from aegisflow.ask_manager.payload import Message
    from aegisflow.ask_manager.provider import Answered, call
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.db import tables as t
    from tests.runtime.test_provider_egress import tls_server
    from tests.usage import NOW

    with tls_server(tmp_path) as (server, ca, received, _, _):
        response = (
            {
                "id": "receipt",
                "model": "cheap",
                "type": "message",
                "content": [{"type": "text", "text": "hello"}],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            }
            if provider == "anthropic"
            else {
                "id": "receipt",
                "model": "cheap",
                "object": "response",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            }
        )
        raw = json.dumps(response).encode()
        setattr(  # noqa: B010
            server,
            "raw_response",
            (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(raw)).encode()
                + b"\r\n\r\n"
                + raw
            ),
        )
        with engine.begin() as conn:
            conn.execute(
                insert(t.runtime_account).values(
                    id="account",
                    provider=provider,
                    label="Fake",
                    status="active",
                    kind="api_key",
                    custom_origin=f"https://provider.test:{server.server_port}",
                    api_path="/v1",
                    credential_version="version",
                )
            )
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *args: ("fake-" + uuid4().hex).encode()
        )

        account = Account(id="account", cli=cli, position=0, epoch=1, model="cheap")
        answer = call_fake(
            call,
            server,
            ca,
            engine=engine,
            data_dir=tmp_path,
            account=account,
            messages=(Message(role="system", content="fixed"), Message(role="user", content="question")),
            output_tokens=50,
            call_id="call",
            still_mine=lambda: True,
            now=NOW,
        )
        assert isinstance(answer, Answered)
        assert answer.text == "hello"
        assert answer.usage.input_total == (None if provider == "anthropic" else 4)
        assert answer.usage.output_total == 2
        assert len(received) == 1
        body = json.loads(received[0][2])
        if provider == "anthropic":
            assert body == {
                "model": "cheap",
                "max_tokens": 50,
                "system": [{"type": "text", "text": "fixed", "cache_control": {"type": "ephemeral"}}],
                "messages": [{"role": "user", "content": "question"}],
            }
        else:
            assert body == {
                "model": "cheap",
                "max_output_tokens": 50,
                "instructions": "fixed",
                "input": [{"role": "user", "content": "question"}],
                "store": False,
            }


def test_lease_lost_before_credential_read(engine, db, tmp_path, monkeypatch):
    from aegisflow.ask_manager.provider import NotSent, call
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.usage import NOW

    def forbidden(*args):
        raise AssertionError("credential read")

    monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", forbidden)
    result = call(
        engine,
        tmp_path,
        Account(id="absent", cli="claude", position=0, epoch=1, model="cheap"),
        (),
        output_tokens=1,
        call_id="call",
        still_mine=lambda: False,
        now=NOW,
    )
    assert result == NotSent(code="lease_lost")


def test_usage_cache_and_missing_fields():
    from aegisflow.ask_manager.provider import _answer
    from tests.usage import NOW

    value = {
        "id": "receipt",
        "model": "model",
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 5, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2},
    }
    answer = _answer(value, "anthropic", "model", "call", NOW)
    assert (
        answer.usage.input_total,
        answer.usage.input_uncached,
        answer.usage.cache_read,
        answer.usage.cache_write,
        answer.usage.output_total,
    ) == (10, 5, 3, 2, None)
    value["model"] = "different"
    answer = _answer(value, "anthropic", "model", "call", NOW)
    assert answer.problem == "protocol" and answer.text == "" and answer.usage.input_total == 10


def test_account_disabled_during_credential_read_is_not_sent(engine, db, tmp_path, monkeypatch):
    from sqlalchemy import insert, update

    from aegisflow.ask_manager.provider import NotSent, call
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account",
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                credential_version="version",
            )
        )

    def read(*args):
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account).where(t.runtime_account.c.id == "account").values(enabled=False)
            )
        return ("fake-" + uuid4().hex).encode()

    monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", read)

    def no_network(*args, **kwargs):
        raise AssertionError("network attempted")

    result = call(
        engine,
        tmp_path,
        Account(id="account", cli="claude", position=0, epoch=1, model="model"),
        (),
        output_tokens=1,
        call_id="call",
        still_mine=lambda: True,
        now=NOW,
        resolver=no_network,
    )
    assert result == NotSent(code="account_changed")


@pytest.mark.parametrize(
    ("fields", "model_status", "expected"),
    [
        ({"enabled": False}, "available", "no_account"),
        ({"needs_signin_at": "now", "needs_signin_code": "expired"}, "available", "needs_signin"),
        ({}, "not_allowed", "model_missing"),
        ({"quota_exhausted_at": "now", "next_try_at": "later"}, "available", "quota"),
        ({"rate_limited_until": "later"}, "available", "rate_limited"),
    ],
)
def test_pick_unavailable_reasons(engine, db, fields, model_status, expected):
    from datetime import timedelta

    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Unavailable, pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    values = {
        k: NOW if v == "now" else NOW + timedelta(minutes=1) if v == "later" else v for k, v in fields.items()
    }
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="anthropic", label="Fake", status="active", kind="api_key", **values
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id="account",
                model="cheap",
                status=model_status,
                source="fake",
                checked_at=NOW,
            )
        )
        result = pick(conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW)
        assert isinstance(result, Unavailable)
        assert result.code == expected


def test_malformed_usage_details_do_not_raise():
    from aegisflow.ask_manager.provider import _answer
    from tests.usage import NOW

    value = {
        "id": "receipt",
        "model": "model",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
        "usage": {"input_tokens": 3, "input_tokens_details": "invalid", "output_tokens_details": "invalid"},
    }
    answer = _answer(value, "openai", "model", "call", NOW)
    assert answer.usage.input_total == 3
    assert answer.usage.cache_read is None
    assert answer.usage.reasoning_output is None


def _http(status, body=b"{}", headers=()):
    reason = b"OK" if status == 200 else b"Error"
    extra = b"".join(name.encode() + b": " + value.encode() + b"\r\n" for name, value in headers)
    return (
        b"HTTP/1.1 "
        + str(status).encode()
        + b" "
        + reason
        + b"\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n"
        + extra
        + b"\r\n"
        + body
    )


def _json_response(provider, *, text="ok", model="cheap", usage=None, **extra):
    if provider == "anthropic":
        value = {
            "id": "receipt",
            "model": model,
            "content": [{"type": "text", "text": text}],
            "usage": usage or {"input_tokens": 1, "output_tokens": 1},
        }
    else:
        value = {
            "id": "receipt",
            "model": model,
            "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
            "usage": usage or {"input_tokens": 1, "output_tokens": 1},
        }
    value.update(extra)
    return json.dumps(value).encode()


def _seed_call_account(engine, server, provider="anthropic", *, account_id="account", **values):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    account_values = {
        "id": account_id,
        "provider": provider,
        "label": "Fake",
        "status": "active",
        "kind": "api_key",
        "custom_origin": f"https://provider.test:{server.server_port}",
        "api_path": "/v1",
        "credential_version": "version",
    }
    account_values.update(values)
    with engine.begin() as conn:
        conn.execute(insert(t.runtime_account).values(**account_values))


def _do_call(engine, tmp_path, server, ca, account, *, still_mine=lambda: True, limits=None, **kwargs):
    from aegisflow.ask_manager.payload import Message
    from aegisflow.ask_manager.provider import call

    return call_fake(
        call,
        server,
        ca,
        engine=engine,
        data_dir=tmp_path,
        account=account,
        messages=(Message(role="user", content="question"),),
        output_tokens=20,
        call_id="call",
        still_mine=still_mine,
        now=kwargs.pop("now", __import__("tests.usage", fromlist=["NOW"]).NOW),
        limits=limits,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    (
        (400, "bad", "protocol"),
        (401, "bad", "key"),
        (402, "bad", "money"),
        (403, "bad", "key"),
        (404, "bad", "model_missing"),
        (413, "bad", "too_large"),
        (429, "bad", "rate_limited"),
        (429, "insufficient_quota", "quota"),
    ),
)
@pytest.mark.parametrize("provider", ("anthropic", "openai"))
def test_call_provider_statuses_are_refused_once(
    engine, db, tmp_path, monkeypatch, status, error, expected, provider
):
    import json

    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Refused
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        payload = json.dumps({"error": {"code": error}}).encode()
        setattr(server, "raw_response", _http(status, payload))  # noqa: B010
        _seed_call_account(engine, server, provider)
        key = "key-" + uuid4().hex
        monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", lambda *a: key.encode())
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(
                id="account",
                cli="claude" if provider == "anthropic" else "codex",
                position=0,
                epoch=1,
                model="cheap",
            ),
        )
        assert isinstance(result, Refused)
        assert result.code == expected
        assert len(received) == 1


@pytest.mark.parametrize("status", (500, 503, 529))
def test_call_server_failures_and_redirect_are_unknown(engine, db, tmp_path, monkeypatch, status):
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Unknown
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(status))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert result == Unknown(code="protocol")
        assert len(received) == 1

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(302, b"", (("Location", "https://provider.test/other"),)))  # noqa: B010
        _seed_call_account(engine, server, account_id="redirect")
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="redirect", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert result == Unknown(code="redirect_refused")
        assert len(received) == 1


@pytest.mark.parametrize(("retry", "returns_at"), (("99999", "bounded"), ("soon", "none"), ("30", "exact")))
def test_call_retry_after_is_bounded(engine, db, tmp_path, monkeypatch, retry, returns_at):
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Refused
    from tests.runtime.test_provider_egress import tls_server
    from tests.usage import NOW

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(429, b'{"error": {"code": "rate"}}', (("Retry-After", retry),)))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
            now=NOW,
        )
        assert isinstance(result, Refused)
        assert result.code == "rate_limited"
        assert result.returns_at == (
            NOW + timedelta(hours=1)
            if returns_at == "bounded"
            else NOW + timedelta(seconds=30)
            if returns_at == "exact"
            else None
        )
        assert len(received) == 1


@pytest.mark.parametrize(
    "payload, expected_type",
    (
        (b"not-json", "unknown"),
        (b"[]", "unknown"),
        (_json_response("anthropic", model="other"), "answered"),
        (_json_response("anthropic", text=""), "answered"),
        (b"{", "unknown"),
    ),
)
def test_call_protocol_answers_never_raise_and_keep_usage(
    engine, db, tmp_path, monkeypatch, payload, expected_type
):
    from aegisflow.ask_manager.provider import Answered, Unknown
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(200, payload))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert isinstance(result, Answered if expected_type == "answered" else Unknown)
        if isinstance(result, Answered):
            assert result.problem == "protocol"
        assert len(received) == 1


def test_call_large_answer_is_protocol_error_with_readable_usage(engine, db, tmp_path, monkeypatch):
    from aegisflow.ask_manager.provider import Answered
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(200, _json_response("anthropic", text="x" * (256 * 1024 + 1))))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert isinstance(result, Answered)
        assert result.problem == "protocol"
        assert result.usage.input_uncached == 1
        assert len(received) == 1


@pytest.mark.parametrize(
    "raw",
    (b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\nshort", b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"),
)
def test_call_no_answer_or_truncated_body_is_unknown(engine, db, tmp_path, monkeypatch, raw):
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Unknown
    from aegisflow.runtime.provider_egress import Limits
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", raw)  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
            limits=Limits(connect=0.2, total=0.5, idle=0.2, body=1024),
        )
        assert isinstance(result, Unknown)
        assert len(received) == 1


def test_call_lease_is_checked_before_read_and_between_chunks(engine, db, tmp_path, monkeypatch):
    from aegisflow.ask_manager.provider import NotSent, Unknown, call
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, first, release):
        _seed_call_account(engine, server)
        reads = []
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential",
            lambda *a: reads.append(1) or ("key-" + uuid4().hex).encode(),
        )
        account = Account(id="account", cli="claude", position=0, epoch=1, model="cheap")
        assert call(
            engine,
            tmp_path,
            account,
            (),
            output_tokens=1,
            call_id="call",
            still_mine=lambda: False,
            now=__import__("tests.usage", fromlist=["NOW"]).NOW,
        ) == NotSent(code="lease_lost")
        assert not reads and not received

        setattr(server, "raw_response", None)  # noqa: B010
        mine = [True, True, False]
        result = _do_call(
            engine, tmp_path, server, ca, account, still_mine=lambda: mine.pop(0) if mine else False
        )
        assert result == Unknown(code="lease_lost")
        assert received
        release.set()
        assert first.wait(1)


@pytest.mark.parametrize("kind", ("private", "wrong_certificate", "invalid_origin"))
def test_call_rejects_unsafe_egress_before_key(engine, db, tmp_path, monkeypatch, kind):
    from aegisflow.ask_manager.provider import NotSent
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path, hostname="wrong.test" if kind == "wrong_certificate" else "provider.test") as (
        server,
        ca,
        received,
        *_,
    ):
        _seed_call_account(engine, server, custom_origin=f"https://provider.test:{server.server_port}")
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        account = Account(id="account", cli="claude", position=0, epoch=1, model="cheap")
        if kind == "private":
            from aegisflow.ask_manager.provider import call
            from aegisflow.runtime.provider_egress import Trust

            result = call(
                engine,
                tmp_path,
                account,
                (),
                output_tokens=1,
                call_id="call",
                still_mine=lambda: True,
                now=__import__("tests.usage", fromlist=["NOW"]).NOW,
                trust=Trust(addresses=("127.0.0.1",), ca_file=str(ca)),
                resolver=lambda *a, **k: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", server.server_port))
                ],
            )
        else:
            if kind == "invalid_origin":
                from aegisflow.runtime.provider_egress import EgressError

                monkeypatch.setattr(
                    "aegisflow.ask_manager.provider.Origin",
                    lambda value: (_ for _ in ()).throw(EgressError("origin_invalid")),
                )
            result = _do_call(engine, tmp_path, server, ca, account)
        assert isinstance(result, NotSent)
        assert result.code in {"address_refused", "tls_failed", "origin_invalid"}
        assert not received


def test_call_after_send_reports_unknown(engine, db, tmp_path, monkeypatch):
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Unknown
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(500))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr(
            "aegisflow.ask_manager.provider.read_credential", lambda *a: ("key-" + uuid4().hex).encode()
        )
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert isinstance(result, Unknown)
        assert len(received) == 1


def test_call_does_not_expose_credential_in_any_surface(engine, db, tmp_path, monkeypatch, caplog, capsys):
    import json

    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import Unknown
    from tests.runtime.test_provider_egress import tls_server

    key = "key-" + uuid4().hex
    with tls_server(tmp_path) as (server, ca, received, *_):
        setattr(server, "raw_response", _http(500, key.encode(), (("X-Echo-Key", key),)))  # noqa: B010
        _seed_call_account(engine, server)
        monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", lambda *a: key.encode())
        result = _do_call(
            engine,
            tmp_path,
            server,
            ca,
            Account(id="account", cli="claude", position=0, epoch=1, model="cheap"),
        )
        assert isinstance(result, Unknown)
        assert key not in repr(result)
        assert key not in json.dumps(result.model_dump(), default=str)
        assert key not in caplog.text
        assert key not in capsys.readouterr().out
        assert len(received) == 1


@pytest.mark.parametrize("change", ("disabled", "revoked", "epoch"))
def test_call_account_change_between_reads_is_not_sent(engine, db, tmp_path, monkeypatch, change):
    from sqlalchemy import insert, update

    from aegisflow.ask_manager.provider import NotSent, call
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.db import tables as t
    from tests.usage import NOW

    account_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id=account_id,
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                credential_version="version",
            )
        )

    def read(*args):
        values = (
            {"enabled": False}
            if change == "disabled"
            else {"status": "revoked", "revoked_at": NOW}
            if change == "revoked"
            else {"epoch": 2}
        )
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account).where(t.runtime_account.c.id == account_id).values(**values)
            )
        return ("key-" + uuid4().hex).encode()

    monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", read)
    result = call(
        engine,
        tmp_path,
        Account(id=account_id, cli="claude", position=0, epoch=1, model="cheap"),
        (),
        output_tokens=1,
        call_id="call",
        still_mine=lambda: True,
        now=NOW,
        resolver=lambda *a, **k: pytest.fail("network"),
    )
    assert result == NotSent(code="account_changed")


@pytest.mark.parametrize("tier", ("cheap", "strong"))
def test_pick_prefers_claude_login_and_selects_requested_tier(engine, db, tier):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        for account_id, kind, position, exhausted in (
            ("setup", "claude_login", 0, False),
            ("first", "api_key", 1, True),
            ("second", "api_key", 2, False),
        ):
            conn.execute(
                insert(t.runtime_account).values(
                    id=account_id,
                    provider="anthropic",
                    label="Fake",
                    status="active",
                    kind=kind,
                    position=position,
                    quota_exhausted_at=NOW if exhausted else None,
                    next_try_at=NOW + timedelta(minutes=1) if exhausted else None,
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=account_id,
                    model=tier,
                    status="available",
                    source="fake",
                    checked_at=NOW,
                )
            )
        selected = pick(conn, tier, {"claude": {tier: tier}}, NOW)
    assert isinstance(selected, Account)
    assert selected.id == "setup"
    assert selected.model == tier
    assert "key" not in repr(selected)


def test_pick_returns_earliest_timed_reason_and_passed_quota_is_usable(engine, db):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Unavailable, pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="late",
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                position=0,
                rate_limited_until=NOW + timedelta(minutes=5),
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="early",
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                position=1,
                rate_limited_until=NOW + timedelta(minutes=2),
            )
        )
        for account_id in ("late", "early"):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=account_id,
                    model="cheap",
                    status="available",
                    source="fake",
                    checked_at=NOW,
                )
            )
        result = pick(conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW)
    assert isinstance(result, Unavailable)
    assert result.code == "rate_limited"
    assert result.returns_at == NOW + timedelta(minutes=2)


def test_pick_quota_next_try_passed_is_usable(engine, db):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.ask_manager.provider import pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account",
                provider="anthropic",
                label="Fake",
                status="active",
                kind="api_key",
                position=0,
                quota_exhausted_at=NOW - timedelta(minutes=2),
                next_try_at=NOW - timedelta(minutes=1),
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id="account",
                model="cheap",
                status="available",
                source="fake",
                checked_at=NOW,
            )
        )
        result = pick(conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW)
    assert isinstance(result, Account)


@pytest.mark.parametrize("provider", ("anthropic", "openai"))
def test_answer_marks_truncated_and_preserves_cache_counters(provider):
    from aegisflow.ask_manager.provider import _answer
    from tests.usage import NOW

    usage: dict[str, object] = {"input_tokens": 4, "output_tokens": 2}
    if provider == "anthropic":
        usage.update(cache_read_input_tokens=3, cache_creation_input_tokens=2)
        value = {
            "model": "cheap",
            "content": [{"type": "text", "text": "ok"}],
            "usage": usage,
            "stop_reason": "max_tokens",
        }
    else:
        usage["input_tokens_details"] = {"cached_tokens": 3}
        value = {
            "model": "cheap",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
            "usage": usage,
            "status": "incomplete",
        }
    answer = _answer(value, provider, "cheap", "call", NOW)
    assert answer.truncated
    assert answer.usage.cache_read == 3


def test_lease_lost_just_before_sending_makes_no_request(engine, db, tmp_path, monkeypatch):
    from aegisflow.ask_manager.provider import NotSent
    from aegisflow.ask_manager.provider import Picked as Account
    from tests.runtime.test_provider_egress import tls_server

    with tls_server(tmp_path) as (server, ca, received, _, _):
        _seed_call_account(engine, server)
        monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", lambda *a: b"fake")
        account = Account(id="account", cli="claude", position=0, epoch=1, model="cheap")
        mine = [True, False]
        result = _do_call(engine, tmp_path, server, ca, account, still_mine=lambda: mine.pop(0))
        assert result == NotSent(code="lease_lost")
        assert not received


@pytest.mark.parametrize("state", ("intended", "file_written", "confirmed"))
def test_account_being_saved_is_not_used(engine, db, owner, tmp_path, monkeypatch, state):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Answered, NotSent
    from aegisflow.ask_manager.provider import Picked as Account
    from aegisflow.db import tables as t
    from tests.runtime.test_provider_egress import tls_server
    from tests.usage import NOW

    identity = "a" * 32
    with tls_server(tmp_path) as (server, ca, received, _, _):
        body = _json_response("anthropic")
        setattr(server, "raw_response", _http(200, body))  # noqa: B010
        _seed_call_account(engine, server, account_id=identity)
        with engine.begin() as conn:
            conn.execute(
                insert(t.runtime_account_draft).values(
                    id="draft",
                    owner_id=owner,
                    account_id=identity,
                    fingerprint="fingerprint",
                    credential_version="next",
                    credential_ciphertext=b"sealed",
                    encryption_key_id="key",
                    form={},
                    state="checked",
                    checked_revision=1,
                    checked_fingerprint="fingerprint",
                    result_code="ok",
                )
            )
            conn.execute(
                insert(t.runtime_account_save_intent).values(
                    id="save",
                    draft_id="draft",
                    owner_id=owner,
                    draft_revision=1,
                    draft_fingerprint="fingerprint",
                    account_id=identity,
                    target_account_id=identity,
                    credential_version="next",
                    state=state,
                    completed_at=NOW if state == "confirmed" else None,
                )
            )
        monkeypatch.setattr("aegisflow.ask_manager.provider.read_credential", lambda *a: b"fake")
        account = Account(id=identity, cli="claude", position=0, epoch=1, model="cheap")
        result = _do_call(engine, tmp_path, server, ca, account)
        if state == "confirmed":
            assert isinstance(result, Answered)
            assert len(received) == 1
        else:
            assert result == NotSent(code="account_changed")
            assert not received


def test_pick_skips_available_model_when_owner_turned_it_off(engine, db):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Unavailable, pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="off", provider="openai", label="Off", status="active", kind="api_key"
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                account_id="off",
                model="model",
                status="available",
                source="fake",
                checked_at=NOW,
                allowed=False,
            )
        )
        result = pick(conn, "cheap", {"codex": {"cheap": "model"}}, NOW)
        assert isinstance(result, Unavailable) and result.code == "model_off"


@pytest.mark.parametrize("work", ("ask", "report", "skill_search", "manager"))
def test_work_choice_keeps_order_and_explicit_api_key(engine, db, owner, work):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Picked, pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        for identity, kind in (("login", "claude_login"), ("key", "api_key")):
            conn.execute(
                insert(t.runtime_account).values(
                    id=identity, provider="anthropic", label="Fake", status="active", kind=kind
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    account_id=identity,
                    model="chosen",
                    allowed=True,
                    status="available",
                    source="fake",
                    checked_at=NOW,
                )
            )
        conn.execute(
            insert(t.assignment).values(
                scope="work",
                revision=1,
                item=work,
                level="",
                choices=[
                    {"account_id": "key", "model": "chosen"},
                    {"account_id": "login", "model": "chosen"},
                ],
                changed_by=owner,
            )
        )
        chosen = pick(conn, "strong", {}, NOW, work=work)
        assert isinstance(chosen, Picked) and chosen.id == "key" and chosen.model == "chosen"


def test_enabled_subscription_blocks_automatic_api_fallback(engine, db):
    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Unavailable, pick
    from aegisflow.db import tables as t
    from tests.usage import NOW

    with engine.begin() as conn:
        for identity, kind in (("login", "chatgpt"), ("key", "api_key")):
            conn.execute(
                insert(t.runtime_account).values(
                    id=identity,
                    provider="openai",
                    label="Fake",
                    status="active",
                    kind=kind,
                    needs_signin_at=NOW if identity == "login" else None,
                    needs_signin_code="auth" if identity == "login" else None,
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    account_id=identity,
                    model="cheap",
                    allowed=True,
                    status="available",
                    source="fake",
                    checked_at=NOW,
                )
            )
        assert pick(conn, "cheap", {"codex": {"cheap": "cheap"}}, NOW) == Unavailable(code="needs_signin")


def test_cli_call_dispatch_and_stop(engine, db, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from threading import Event

    from sqlalchemy import insert

    from aegisflow.ask_manager.provider import Picked, Unknown, call
    from aegisflow.db import tables as t
    from tests.usage import NOW

    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id=identity, provider="anthropic", label="Fake", status="active", kind="claude_login"
            )
        )
    seen = Event()

    @contextmanager
    def loan(*a, **kw):
        yield object()

    def answer(*a, **kw):
        assert kw["credential"] == "claude_login"
        assert kw["model"] == "cheap" and kw["output_tokens"] == 10
        seen.set()
        assert kw["stop"].wait(2)
        return Unknown(code="stopped")

    monkeypatch.setattr("aegisflow.runtime.login.borrow_login", loan)
    monkeypatch.setattr("aegisflow.runtime.cli_answer.answer", answer)
    result = call(
        engine,
        tmp_path,
        Picked(id=identity, cli="claude", position=0, epoch=1, kind="claude_login", model="cheap"),
        (),
        output_tokens=10,
        call_id="call",
        still_mine=lambda: not seen.is_set(),
        now=NOW,
        docker=object(),
        binaries={"claude": lambda: object()},
    )
    assert result == Unknown(code="stopped")


@pytest.mark.parametrize("work", ("ask", "report", "skill_search", "manager"))
@pytest.mark.parametrize(
    "scenario,expected",
    (
        ("order", "claude-first"),
        ("codex", "codex"),
        ("disabled", "key"),
        ("quota", "quota"),
        ("busy", "busy"),
        ("empty", "no_account"),
        ("override", "override"),
    ),
)
def test_work_automatic_choice_matrix(engine, db, work, scenario, expected):
    from aegisflow.ask_manager import provider
    from aegisflow.orchestration.selector import Account, Assignment, Facts
    from tests.usage import NOW

    tier = "strong" if work == "manager" else "cheap"

    def account(identity, cli, kind, position=0, **kw):
        return Account(
            id=identity,
            cli=cli,
            kind=kind,
            position=position,
            epoch=1,
            models=((tier, "available"), ("override", "available")),
            allowed_models=(tier, "override"),
            **kw,
        )

    accounts = (
        account("claude-later", "claude", "claude_login", 2),
        account("claude-first", "claude", "claude_login", 1),
        account("codex", "codex", "chatgpt", 0),
        account("key", "codex", "api_key", -1),
    )
    if scenario == "codex":
        accounts = accounts[2:]
    if scenario == "disabled":
        accounts = tuple(
            a.model_copy(update={"enabled": False}) if a.kind != "api_key" else a for a in accounts
        )
    if scenario == "quota":
        accounts = tuple(
            a.model_copy(update={"quota_exhausted_at": NOW}) if a.kind != "api_key" else a for a in accounts
        )
    if scenario == "busy":
        accounts = tuple(
            a.model_copy(update={"running_count": a.max_parallel}) if a.kind != "api_key" else a
            for a in accounts
        )
    assignments = (
        (Assignment(scope="work", item=work, level="", revision=1, choices=()),)
        if scenario == "empty"
        else ()
    )
    facts = Facts(
        accounts=accounts,
        assignments=assignments,
        automatic_models=(("claude", tier, "override"),) if scenario == "override" else (),
    )
    selected = provider.pick(
        db,
        defaults={cli: {tier: tier} for cli in ("claude", "codex")},
        now=NOW,
        work=work,
        facts=facts,
        waiting=frozenset(),
    )
    if scenario in ("quota", "busy", "empty"):
        assert selected == provider.Unavailable(code=expected)
    else:
        assert isinstance(selected, provider.Picked)
        assert selected.model == ("override" if scenario == "override" else tier)
        assert selected.id == ("claude-first" if scenario == "override" else expected)


def test_signed_in_due_quota_keeps_stage_probe_exclusive(engine, db):
    from aegisflow.ask_manager import provider
    from aegisflow.orchestration.selector import Account, Facts
    from tests.usage import NOW

    candidate = Account(
        id="login",
        cli="codex",
        kind="chatgpt",
        position=0,
        epoch=1,
        models=(("cheap", "available"),),
        allowed_models=("cheap",),
        running_count=1,
        max_parallel=2,
        quota_exhausted_at=NOW,
        next_try_at=NOW - timedelta(seconds=1),
    )
    selected = provider.pick(
        db,
        "cheap",
        {"codex": {"cheap": "cheap"}},
        NOW,
        facts=Facts(accounts=(candidate,)),
        waiting=frozenset(),
    )
    assert selected == provider.Unavailable(code="busy")


def test_automatic_api_fallback_preserves_global_position(engine, db):
    from aegisflow.ask_manager import provider
    from aegisflow.orchestration.route_rules import Cli
    from aegisflow.orchestration.selector import Account, Facts
    from tests.usage import NOW

    positions: tuple[tuple[Cli, int], ...] = (("claude", 1), ("codex", 0))
    accounts = tuple(
        Account(
            id=cli,
            cli=cli,
            kind="api_key",
            position=position,
            epoch=1,
            models=(("cheap", "available"),),
            allowed_models=("cheap",),
        )
        for cli, position in positions
    )
    selected = provider.pick(
        db,
        "cheap",
        {cli: {"cheap": "cheap"} for cli in ("claude", "codex")},
        NOW,
        facts=Facts(accounts=accounts),
        waiting=frozenset(),
    )
    assert isinstance(selected, provider.Picked) and selected.id == "codex"
