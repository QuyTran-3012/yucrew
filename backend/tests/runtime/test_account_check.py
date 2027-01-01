import contextlib
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.runtime import account_check as check
from aegisflow.runtime import accounts as a
from aegisflow.runtime.provider_egress import Trust
from aegisflow.runtime.provider_egress_wire import Limits
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.conftest import *  # noqa: F403
from tests.runtime.test_claude_login import credentials
from tests.runtime.test_provider_egress import certificate_files


@pytest.fixture
def owner(engine, db):
    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=identity, kind="owner", name="Owner"))
    return identity


@contextlib.contextmanager
def provider(tmp_path, mode, secret):
    ca, private = certificate_files(tmp_path)
    seen = []
    styles: list[str] = []
    initial_mode = mode
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self):
            self.reply(None)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(body)

        def reply(self, body):
            mode = getattr(self.server, "check_mode", initial_mode)
            seen.append((self.path, body))
            styles.append("x_api_key" if self.headers.get("x-api-key") else "bearer")
            if mode == "timeout":
                release.wait(2)
            if mode in ("not_allowed_small", "not_allowed_new"):
                denied = "small" if mode == "not_allowed_small" else "new-model"
                mode = "not_allowed" if body is not None and body["model"] == denied else "ok"
            status = {
                "key": 401,
                "quota": 429,
                "money": 402,
                "model_missing": 404,
                "none": 404,
                "address": 302,
                "rate_limit": 429,
                "not_allowed": 403,
            }.get(mode, 200)
            if mode in ("model_missing", "not_allowed") and body is None:
                status = 200
            if mode == "none" and body is not None:
                status = 200
            value = (
                {
                    "data": (
                        [{"id": chr(34) * 195 + str(i)} for i in range(500)]
                        if mode == "catalog"
                        else [{"id": "small"}, {"id": "large"}, {"id": secret}]
                    )
                }
                if body is None
                else {
                    "model": "other" if mode == "protocol" else body["model"],
                    "type": "message",
                    "content": [{"type": "text", "text": secret}],
                    "object": "response",
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                }
            )
            if status != 200:
                value = {
                    "error": {
                        "code": "insufficient_quota"
                        if mode == "quota"
                        else "model_not_allowed"
                        if mode == "not_allowed"
                        else secret,
                        "message": secret,
                    }
                }
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(raw)

    class ProviderServer(ThreadingHTTPServer):
        check_mode: str
        styles: list[str]

    server = ProviderServer(("127.0.0.1", 0), Handler)
    server.check_mode = mode
    server.styles = styles
    server.daemon_threads = True
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, private)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, Trust(("127.0.0.1",), str(ca)), seen
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize("cli", ("anthropic", "openai"))
@pytest.mark.parametrize(
    "mode",
    (
        "ok",
        "none",
        "address",
        "key",
        "quota",
        "money",
        "model_missing",
        "protocol",
        "timeout",
        "rate_limit",
        "not_allowed",
        "catalog",
    ),
)
def test_check_codes_protocol_and_no_secret(engine, db, tmp_path, owner, caplog, mode, cli):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, mode, secret) as (server, trust, seen):
        with engine.begin() as conn:
            item = a.create_draft(
                conn,
                owner,
                a.AccountForm(
                    provider=cli,
                    kind="api_key",
                    label="Local",
                    models=("small", "large"),
                    custom_origin=f"https://provider.test:{server.server_port}",
                    api_path="/v1",
                ),
                secret,
            )
        check.run_check(
            engine,
            box,
            item["id"],
            "worker",
            trust=trust,
            # Chỉ ca quá giờ dùng hạn chặt; ca khác không phụ thuộc tải của máy.
            limits=Limits(connect=1, idle=0.1, total=0.3)
            if mode == "timeout"
            else Limits(connect=10, idle=10, total=30),
            resolver=lambda *_args, **_kw: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
    assert server.styles and set(server.styles) == {"bearer"}
    row = db.execute(select(t.runtime_account_draft)).mappings().one()
    expected = {"none": "ok", "catalog": "ok", "rate_limit": "protocol", "not_allowed": "model_missing"}.get(
        mode, mode
    )
    assert row["result_code"] == expected
    assert row["state"] == ("checked" if mode in ("ok", "none", "catalog") else "failed")
    assert bool(secret not in str(row))
    assert bool(secret not in caplog.text)
    assert bool(secret not in str(db.execute(select(t.audit_log)).all()))
    if mode in ("ok", "none", "catalog"):
        posts = tuple((path, body) for path, body in seen if body is not None)
        assert len(posts) == 2
        assert all(path == ("/v1/messages" if cli == "anthropic" else "/v1/responses") for path, _ in posts)
        assert all("messages" in body if cli == "anthropic" else "input" in body for _, body in posts)
        if mode == "none":
            assert "none" in row["result"]["lines"]


def test_check_rejects_private_dns_before_sending_key(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    with engine.begin() as conn:
        item = a.create_draft(
            conn,
            owner,
            a.AccountForm(
                provider="openai",
                kind="api_key",
                label="Local",
                models=("small", "large"),
                custom_origin="https://provider.test",
                api_path="/v1",
            ),
            "fake-" + uuid4().hex,
        )
    check.run_check(
        engine,
        box,
        item["id"],
        "worker",
        resolver=lambda *_args, **_kw: socket.getaddrinfo("127.0.0.1", 443, type=socket.SOCK_STREAM),
    )
    assert db.scalar(select(t.runtime_account_draft.c.result_code)) == "address"


@pytest.mark.parametrize("purpose", ("check", "models"))
def test_check_existing_account_without_api_reading_file(engine, db, tmp_path, owner, purpose):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, "ok", secret) as (server, trust, _):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        with engine.begin() as conn:
            initial = a.create_draft(conn, owner, form, secret)
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_args, **_kw: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        check.run_check(engine, box, initial["id"], "worker", **kwargs)
        with engine.begin() as conn:
            initial = a.read_draft(conn, owner, initial["id"])
            intent = a.save_draft(conn, owner, initial["id"], initial["revision"], initial["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            account = conn.scalar(select(t.runtime_account.c.id))
            item = a.create_draft(conn, owner, form, None, account_id=account, purpose=purpose)
        assert check.run_check(engine, box, item["id"], "worker", **kwargs)
    row = (
        db.execute(select(t.runtime_account_draft).where(t.runtime_account_draft.c.id == item["id"]))
        .mappings()
        .one()
    )
    assert row["result_code"] == "ok" and row["credential_ciphertext"] is None
    assert all(r.status == "available" for r in db.execute(select(t.runtime_account_model)))
    with engine.begin() as conn, pytest.raises(a.AccountError, match="credential_changed"):
        a.create_draft(
            conn,
            owner,
            form.model_copy(update={"custom_origin": "https://different.test"}),
            None,
            account_id=account,
            purpose=purpose,
        )


def test_listing_does_not_change_prior_model_evidence(engine, db, tmp_path, owner):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, "ok", secret) as (server, trust, _):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_args, **_kw: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            item = a.create_draft(conn, owner, form, secret)
        check.run_check(engine, box, item["id"], "worker", **kwargs)
        with engine.begin() as conn:
            item = a.read_draft(conn, owner, item["id"])
            intent = a.save_draft(conn, owner, item["id"], item["revision"], item["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            identity = conn.scalar(select(t.runtime_account.c.id))
            item = a.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
        server.check_mode = "not_allowed_small"
        check.run_check(engine, box, item["id"], "worker", **kwargs)
    statuses = {r.model: r.status for r in db.execute(select(t.runtime_account_model))}
    assert statuses == {"small": "available", "large": "available"}


@pytest.mark.parametrize(("provider_name", "kind"), (("anthropic", "claude_login"), ("openai", "chatgpt")))
def test_subscription_check_requires_cli_without_connection(engine, db, tmp_path, owner, provider_name, kind):
    box = WorkerBox(engine, tmp_path)
    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(a.ACCOUNT).values(
                id=identity, provider=provider_name, kind=kind, label="Test", status="active"
            )
        )
        item = a.create_draft(
            conn,
            owner,
            a.AccountForm(provider=provider_name, kind=kind, label="Test"),
            None,
            account_id=identity,
            purpose="check",
        )

    def no_connection(*args, **kwargs):
        pytest.fail("unexpected connection")

    check.run_check(engine, box, item["id"], "worker", resolver=no_connection)
    assert db.scalar(select(t.runtime_account_draft.c.result_code)) == "cli_unavailable"


def test_replacement_crash_blocks_check_and_spawn_until_reconciled(engine, db, tmp_path, owner):
    from datetime import UTC, datetime, timedelta

    from aegisflow.runtime.gates import may_spawn
    from aegisflow.runtime.profiles import BinaryIdentity
    from aegisflow.settings import Settings

    box = WorkerBox(engine, tmp_path)
    secret = "fake-" + uuid4().hex
    with provider(tmp_path, "ok", secret) as (server, trust, seen):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="A",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_a, **_k: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            item = a.create_draft(conn, owner, form, secret)
        assert check.run_check(engine, box, item["id"], "worker", **kwargs)
        with engine.begin() as conn:
            item = a.read_draft(conn, owner, item["id"])
            intent = a.save_draft(conn, owner, item["id"], item["revision"], item["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            identity = conn.scalar(select(t.runtime_account.c.id))
            check_item = a.create_draft(conn, owner, form, None, account_id=identity, purpose="check")
            new_form = form.model_copy(update={"api_path": "/v2"})
            replacement = a.create_draft(conn, owner, new_form, "fake-" + uuid4().hex, account_id=identity)
        assert check.run_check(engine, box, replacement["id"], "worker", **kwargs)
        with engine.begin() as conn:
            replacement = a.read_draft(conn, owner, replacement["id"])
            intent = a.save_draft(
                conn, owner, replacement["id"], replacement["revision"], replacement["fingerprint"]
            )

        def crash(point):
            if point == "rename":
                raise RuntimeError("crash")

        with pytest.raises(RuntimeError):
            a.process_save(engine, tmp_path, box, intent, checkpoint=crash)
        key = tmp_path / "gate-key"
        key.write_text("fake")
        settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, key_file=key)
        from tests.runtime.conftest import supported_cli_version

        binary = BinaryIdentity(path="fake", sha256="a" * 64, version=supported_cli_version("claude"))
        with engine.begin() as conn:
            conn.execute(
                insert(t.runtime_profile).values(
                    id="p",
                    cli="claude",
                    cli_version=supported_cli_version("claude"),
                    os="linux",
                    backend="x",
                    binary_sha256="a" * 64,
                    status="enabled",
                    report={},
                    report_digest="d",
                    certified_at=datetime.now(UTC),
                )
            )
            assert may_spawn(conn, settings, "p", identity, binary) == "account_changing"
        count = len(seen)
        assert not check.run_check(engine, box, check_item["id"], "worker", **kwargs)
        assert len(seen) == count
        with engine.begin() as conn:
            row = (
                conn.execute(
                    select(t.runtime_account_draft).where(t.runtime_account_draft.c.id == check_item["id"])
                )
                .mappings()
                .one()
            )
            assert row["state"] == "checking" and row["result_code"] is None
            conn.execute(
                update(t.runtime_account_draft)
                .where(t.runtime_account_draft.c.id == check_item["id"])
                .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        a.reconcile_saves(engine, tmp_path, box)
        with engine.begin() as conn:
            assert may_spawn(conn, settings, "p", identity, binary) is None
        # Đóng lượt cũ trước khi kiểm key đã xác nhận.
        with engine.begin() as conn:
            old_check = a.read_draft(conn, owner, check_item["id"])
            a.cancel_draft(conn, owner, check_item["id"], old_check["revision"])
            check_item = a.create_draft(conn, owner, new_form, None, account_id=identity, purpose="check")
        assert check.run_check(engine, box, check_item["id"], "worker", **kwargs)
        assert len(seen) > count and all(path.startswith("/v2/") for path, _ in seen[count:])


@pytest.mark.parametrize("code", ("ok", "key", "quota", "model_missing", "protocol", "timeout"))
def test_subscription_model_codes_and_no_egress(tmp_path, monkeypatch, code):
    from threading import Event
    from types import SimpleNamespace

    secret = ("fake-" + uuid4().hex).encode()
    calls = []
    monkeypatch.setattr(check, "ask_model", lambda *a, **kw: calls.append(kw) or SimpleNamespace(code=code))
    monkeypatch.setattr(check, "Egress", lambda *a, **kw: pytest.fail("unexpected egress"))
    monkeypatch.setattr(a, "binding", lambda claim: None)
    claim = {
        "id": uuid4().hex,
        "form": {"kind": "claude_login", "models": ("small", "small")},
        "credential_ciphertext": b"sealed",
    }
    claim["account_id"] = uuid4().hex
    credentials(tmp_path / "runtime/accounts" / claim["account_id"] / "login").write_bytes(secret)
    box = SimpleNamespace(data_dir=tmp_path, open=lambda *args: secret)
    result = {"lines": [], "models": []}
    if code == "ok":
        check.check_subscription(
            None, box, claim, result, docker=object(), binaries={"claude": lambda: object()}, stop=Event()
        )
        assert result["models"] == [{"model": "small", "status": "available"}]
    else:
        with pytest.raises(check.CheckFailure) as failure:
            check.check_subscription(
                None, box, claim, result, docker=object(), binaries={"claude": lambda: object()}, stop=Event()
            )
        assert failure.value.code == code
    assert len(calls) == 1
    assert secret.decode() not in str(result)


def allow_models(conn, identity, names):
    for model in dict.fromkeys(names):
        conn.execute(
            insert(t.runtime_account_model).values(
                account_id=identity,
                model=model,
                status="available",
                allowed=True,
                source="fake",
                checked_at=func.now(),
            )
        )


def subscription_draft(engine, data_dir, owner, *, cheap="small", strong="large"):
    identity = uuid4().hex
    credentials(data_dir / "runtime/accounts" / identity / "login")
    with engine.begin() as conn:
        conn.execute(
            insert(a.ACCOUNT).values(
                id=identity, provider="anthropic", kind="claude_login", label="Test", status="active"
            )
        )
        allow_models(conn, identity, (cheap, strong))
        conn.execute(
            insert(t.automatic_model),
            [
                dict(cli="claude", tier=tier, model=model, revision=1, changed_by=owner)
                for tier, model in (("cheap", cheap), ("strong", strong))
            ],
        )
        return a.create_draft(
            conn,
            owner,
            a.AccountForm(
                provider="anthropic",
                kind="claude_login",
                label="Test",
                models=(cheap, strong),
            ),
            None,
            account_id=identity,
            purpose="check",
        )


def test_subscription_stops_when_lease_lost_between_models(engine, db, tmp_path, owner, monkeypatch):
    from types import SimpleNamespace

    box = WorkerBox(engine, tmp_path)
    item = subscription_draft(engine, tmp_path, owner, cheap="small", strong="large")
    calls = []

    def ask(*args, **kwargs):
        calls.append(kwargs["model"])
        with engine.begin() as conn:
            conn.execute(update(a.DRAFT).where(a.DRAFT.c.id == item["id"]).values(worker_id="other"))
        return SimpleNamespace(code="ok")

    monkeypatch.setattr(check, "ask_model", ask)
    assert not check.run_check(
        engine, box, item["id"], "worker", docker=object(), binaries={"claude": lambda: object()}
    )
    assert calls == ["small"]
    with engine.connect() as conn:
        assert conn.scalar(select(a.DRAFT.c.state).where(a.DRAFT.c.id == item["id"])) == "checking"


def test_busy_subscription_login_defers_result(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from threading import Event
    from types import SimpleNamespace

    from aegisflow.runtime.login import LoginRejected

    @contextmanager
    def busy(*args, **kwargs):
        raise LoginRejected("login_busy")
        yield

    monkeypatch.setattr(check, "borrow_login", busy)
    claim = {
        "id": uuid4().hex,
        "account_id": uuid4().hex,
        "form": {"kind": "chatgpt", "models": ("small", "small")},
    }
    result = {"lines": [], "models": []}
    with pytest.raises(a.AccountError) as error:
        check.check_subscription(
            None,
            SimpleNamespace(data_dir=tmp_path),
            claim,
            result,
            docker=object(),
            binaries={"codex": lambda: object()},
            stop=Event(),
        )
    assert error.value.code == "account_busy"
    assert result == {"lines": [], "models": []}


def test_real_claude_saved_login_subscription(engine, db, owner, docker, cli_case):  # noqa: F811
    from threading import Event
    from types import SimpleNamespace

    from aegisflow.runtime.controller import TestEndpoint as Endpoint

    original, _, _, _ = cli_case
    box = WorkerBox(engine, original.data_dir)
    item = subscription_draft(engine, original.data_dir, owner, cheap=original.model, strong=original.model)
    from time import time

    credential = original.data_dir / "runtime/accounts" / item["account_id"] / "login/.credentials.json"
    credential.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": original.token_path.read_text(),
                    "refreshToken": uuid4().hex,
                    "expiresAt": int((time() + 7200) * 1000),
                    "scopes": ["user:inference", "user:profile"],
                    "subscriptionType": "max",
                }
            }
        )
    )

    @contextlib.contextmanager
    def network(_):
        yield SimpleNamespace(internal=original.network, proxy_url=None)

    endpoint = Endpoint(origin="http://model:8080", trust=Trust(), network=original.network)
    assert check.run_check(
        engine,
        box,
        item["id"],
        "worker",
        docker=docker,
        binaries={"claude": lambda: original.binary},
        stop=Event(),
        test_endpoint=endpoint,
        network=network,
    )
    with engine.connect() as conn:
        row = conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == item["id"])).mappings().one()
    assert row["result_code"] == "ok"
    assert [model["status"] for model in row["result"]["models"]] == ["available"]


from .test_controller import cli_case  # noqa: E402, F401


def test_real_codex_saved_subscription_refresh(engine, db, owner, docker, make_lab):  # noqa: F811
    from threading import Event

    from .test_codex_adapter_login import NEW, expired_login

    lab = make_lab(cli="codex")
    account = expired_login(lab)
    lab.stub(TURNS='[{"text":"done"}]')
    box = WorkerBox(engine, lab.data)
    with engine.begin() as conn:
        conn.execute(update(a.ACCOUNT).where(a.ACCOUNT.c.id == lab.account).values(kind="chatgpt"))
        allow_models(conn, lab.account, ("gpt-5.2-codex",))
        item = a.create_draft(
            conn,
            owner,
            a.AccountForm(
                provider="openai",
                kind="chatgpt",
                label="Test",
                models=("gpt-5.2-codex", "gpt-5.2-codex"),
            ),
            None,
            account_id=lab.account,
            purpose="check",
        )
    before = {path.name for path in (lab.data / "runtime").iterdir()} - {"checks"}
    assert check.run_check(
        engine,
        box,
        item["id"],
        "worker",
        docker=docker,
        binaries={"codex": lambda: lab.binary},
        stop=Event(),
        test_endpoint=lab.test_endpoint,
        network=lab.attached,
    )
    with engine.connect() as conn:
        row = conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == item["id"])).mappings().one()
    assert row["result_code"] == "ok"
    assert [model["status"] for model in row["result"]["models"]] == ["available"]
    assert json.loads((account / "login/auth.json").read_text())["tokens"]["refresh_token"] == NEW
    assert not (account / "login.run").exists()
    assert not list((lab.data / "runtime" / "checks").iterdir())
    assert {path.name for path in (lab.data / "runtime").iterdir()} - {"checks"} == before


from tests.orchestration.conftest import *  # noqa: E402, F403
from tests.usage.test_worker_budget import model_case  # noqa: E402, F401

from .routed_lab import make_lab  # noqa: E402, F401
from .test_controller import session_root  # noqa: E402, F401


@pytest.mark.parametrize("case", ("docker", "missing", "failed"))
def test_subscription_unavailable_without_certified_cli(tmp_path, monkeypatch, case):
    from threading import Event
    from types import SimpleNamespace

    def broken():
        raise RuntimeError("private")

    monkeypatch.setattr(check, "ask_model", lambda *args, **kwargs: pytest.fail("unexpected CLI"))
    monkeypatch.setattr(check, "Egress", lambda *args, **kwargs: pytest.fail("unexpected egress"))
    claim = {"form": {"kind": "claude_login"}}
    with pytest.raises(check.CheckFailure) as error:
        check.check_subscription(
            None,
            SimpleNamespace(data_dir=tmp_path),
            claim,
            {"lines": [], "models": []},
            docker=None if case == "docker" else object(),
            binaries={} if case == "missing" else {"claude": broken},
            stop=Event(),
        )
    assert error.value.code == "cli_unavailable"


def test_busy_login_leaves_draft_for_retry(engine, db, tmp_path, owner, monkeypatch):
    from contextlib import contextmanager
    from threading import Event

    from aegisflow.admin.runtime import add_account
    from aegisflow.runtime.login import LoginRejected

    box = WorkerBox(engine, tmp_path)
    account = add_account(engine, tmp_path, "openai", "Test", lambda: "fake-" + uuid4().hex)
    with engine.begin() as conn:
        conn.execute(update(a.ACCOUNT).where(a.ACCOUNT.c.id == account).values(kind="chatgpt"))
        allow_models(conn, account, ("small",))
        item = a.create_draft(
            conn,
            owner,
            a.AccountForm(provider="openai", kind="chatgpt", label="Test", models=("small", "small")),
            None,
            account_id=account,
            purpose="check",
        )

    @contextmanager
    def busy(*args, **kwargs):
        raise LoginRejected("login_busy")
        yield

    monkeypatch.setattr(check, "borrow_login", busy)
    assert not check.run_check(
        engine, box, item["id"], "worker", docker=object(), binaries={"codex": lambda: object()}, stop=Event()
    )
    with engine.connect() as conn:
        row = conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == item["id"])).mappings().one()
    assert row["state"] == "checking"
    assert row["result_code"] is None
    assert row["lease_expires_at"] is not None


def test_worker_stop_leaves_the_draft_for_the_next_worker(engine, db, tmp_path, owner, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    box = WorkerBox(engine, tmp_path)
    item = subscription_draft(engine, tmp_path, owner, cheap="small", strong="small")
    stop = Event()

    def ask(*args, **kwargs):
        stop.set()
        return SimpleNamespace(code="protocol")

    monkeypatch.setattr(check, "ask_model", ask)
    assert not check.run_check(
        engine, box, item["id"], "worker", docker=object(), binaries={"claude": lambda: object()}, stop=stop
    )
    with engine.connect() as conn:
        row = conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == item["id"])).mappings().one()
    assert (row["state"], row["result_code"]) == ("checking", None)
    assert row["credential_ciphertext"] is None
    assert row["account_id"] == item["account_id"]


def test_initial_models_continue_after_refusal_and_keep_results(monkeypatch):
    form = dict(
        provider="anthropic",
        kind="api_key",
        custom_origin=None,
        api_path=None,
        auth_style=None,
        models=("one", "two", "three"),
    )
    seen = []
    renewals = []

    def request(_egress, method, _path, payload: Any = None):
        if method == "GET":
            return 200, {"data": []}
        model = payload["model"]
        seen.append(model)
        if model == "two":
            return 403, {"error": {"code": "model_not_allowed"}}
        return 200, {"model": model, "type": "message", "content": []}

    monkeypatch.setattr(check, "_request", request)
    result = {"lines": [], "models": []}
    assert (
        check._check(
            form,
            "fake",
            result,
            trust=None,
            limits=Limits(),
            resolver=None,
            purpose="save",
            renew=lambda: renewals.append(len(seen)),
        )
        is None
    )
    assert seen == ["one", "two", "three"]
    assert renewals == [1, 2]
    assert {m["model"]: m["status"] for m in result["models"]} == {
        "one": "available",
        "two": "not_allowed",
        "three": "available",
    }


def test_models_refresh_fences_concurrent_account_edit(engine, db, tmp_path, owner, monkeypatch):
    box = WorkerBox(engine, tmp_path)
    secret = "fake-" + uuid4().hex
    with provider(tmp_path, "ok", secret) as (server, trust, _):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_a, **_k: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            initial = a.create_draft(conn, owner, form, secret)
        check.run_check(engine, box, initial["id"], "worker", **kwargs)
        with engine.begin() as conn:
            initial = a.read_draft(conn, owner, initial["id"])
            intent = a.save_draft(conn, owner, initial["id"], initial["revision"], initial["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            identity = conn.scalar(select(t.runtime_account.c.id))
            draft = a.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
        original = check._request
        edited = []

        def edit_during_check(egress, method, path, payload=None):
            if method == "GET" and not edited:
                with engine.begin() as conn:
                    conn.execute(
                        update(t.runtime_account)
                        .where(t.runtime_account.c.id == identity)
                        .values(revision=t.runtime_account.c.revision + 1)
                    )
                edited.append(True)
            return original(egress, method, path, payload)

        monkeypatch.setattr(check, "_request", edit_during_check)
        check.run_check(engine, box, draft["id"], "worker", **kwargs)
        with engine.connect() as conn:
            assert a.read_draft(conn, owner, draft["id"])["result_code"] == "account_changed"
        assert edited == [True]


def test_initial_models_keep_successes_after_quota(monkeypatch):
    form = dict(
        provider="anthropic",
        kind="api_key",
        custom_origin=None,
        api_path=None,
        auth_style=None,
        models=("one", "two", "three"),
    )
    calls = []

    def request(_egress, method, _path, payload: Any = None):
        if method == "GET":
            return 200, {"data": []}
        calls.append(payload["model"])
        if payload["model"] == "two":
            return 429, {"error": {"code": "quota_exceeded"}}
        return 200, {"model": payload["model"], "type": "message", "content": []}

    monkeypatch.setattr(check, "_request", request)
    result = {"lines": [], "models": []}
    assert (
        check._check(
            form,
            "fake",
            result,
            trust=None,
            limits=Limits(),
            resolver=None,
            purpose="save",
        )
        is None
    )
    assert calls == ["one", "two", "three"]
    assert result["models"] == [
        {"model": "one", "status": "available"},
        {"model": "three", "status": "available"},
    ]


def test_null_models_use_worker_defaults(monkeypatch):
    form = dict(
        provider="anthropic",
        kind="api_key",
        custom_origin=None,
        api_path=None,
        auth_style=None,
        models=(),
    )
    calls = []

    def request(_egress, method, _path, payload: Any = None):
        if method == "GET":
            return 200, {"data": []}
        calls.append(payload["model"])
        return 200, {"model": payload["model"], "type": "message", "content": []}

    monkeypatch.setattr(check, "_request", request)
    check._check(
        form,
        "fake",
        {"lines": [], "models": []},
        trust=None,
        limits=Limits(),
        resolver=None,
        model_defaults=(("claude", "cheap", "one"), ("claude", "strong", "two")),
    )
    assert calls == ["one", "two"]


def test_lease_renewal_is_guarded_and_capped(engine, db, tmp_path, owner):
    from datetime import timedelta

    WorkerBox(engine, tmp_path)
    form = a.AccountForm(provider="anthropic", kind="api_key", label="Test", models=("one", "two"))
    with engine.begin() as conn:
        now = a._now(conn, None)
        draft = a.create_draft(
            conn, owner, form, "fake-" + uuid4().hex, now=now - timedelta(minutes=9, seconds=30)
        )
        claim = a.claim_draft(conn, draft["id"], "worker")
        assert claim is not None
        assert claim["lease_expires_at"] <= claim["expires_at"]
        conn.execute(
            update(a.DRAFT)
            .where(a.DRAFT.c.id == draft["id"])
            .values(lease_expires_at=now + timedelta(seconds=1))
        )
    check._renew_lease(engine, claim)
    with engine.connect() as conn:
        row = conn.execute(select(a.DRAFT).where(a.DRAFT.c.id == draft["id"])).mappings().one()
        assert row["lease_expires_at"] == row["expires_at"]
    with pytest.raises(check.LeaseLost):
        check._renew_lease(engine, dict(claim, worker_id="other"))


@pytest.mark.parametrize("refused", [False, True])
def test_listing_does_not_change_model_selection(engine, db, tmp_path, owner, refused, caplog):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, "ok", secret) as (server, trust, _):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_a, **_k: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            draft = a.create_draft(conn, owner, form, secret)
        check.run_check(engine, box, draft["id"], "worker", **kwargs)
        with engine.begin() as conn:
            draft = a.read_draft(conn, owner, draft["id"])
            intent = a.save_draft(conn, owner, draft["id"], draft["revision"], draft["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            conn.execute(
                insert(t.automatic_model).values(
                    cli="claude",
                    tier="strong",
                    model="large",
                    revision=1,
                    changed_by=owner,
                )
            )
            old = conn.execute(select(t.runtime_account)).mappings().one()
            identity = old["id"]
            changed = form.model_copy(update={"models": ("small", "new-model")})
            draft = a.create_draft(conn, owner, changed, None, account_id=identity, purpose="models")
        if refused:
            server.check_mode = "not_allowed_new"
        check.run_check(engine, box, draft["id"], "worker", **kwargs)
        with engine.connect() as conn:
            current = (
                conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity))
                .mappings()
                .one()
            )
            result = a.read_draft(conn, owner, draft["id"])
            assert "strong_model" not in current
            assert current["revision"] == old["revision"]
            assert current["epoch"] == old["epoch"]
            assert result["result_code"] == "ok"
            leaked = secret in str(result)
            assert not leaked
            records = [
                conn.execute(select(table)).all()
                for table in (t.runtime_account, t.runtime_account_draft, t.runtime_account_model)
            ]
            assert not any(secret in str(record) for rows in records for record in rows)
            assert secret not in caplog.text
            from datetime import UTC, datetime

            from aegisflow.orchestration.selector import Chosen, Step, load_facts, select_route
            from tests.orchestration.test_selector import RULES, STAGE

            choice = select_route(
                load_facts(conn, datetime.now(UTC)),
                Step(),
                RULES,
                STAGE,
                None,
                False,
                frozenset(("claude", "codex")),
                frozenset(("claude", "codex")),
                None,
                {},
                datetime.now(UTC),
            )
            assert isinstance(choice, Chosen)
            assert choice.model == "large"


def test_key_replaced_during_models_check_fences_result(engine, db, tmp_path, owner, monkeypatch):
    from tests.runtime.test_accounts import form, intend, passed

    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        draft = a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
    replaced = []

    def request(_egress, method, _path, payload: Any = None):
        if method == "GET":
            if not replaced:
                replaced.append(True)
                replacement = passed(engine, box, owner, account_id=identity)
                a.process_save(engine, tmp_path, box, intend(engine, owner, replacement))
            return 200, {"data": []}
        return 200, {"model": payload["model"], "type": "message", "content": []}

    monkeypatch.setattr(check, "_request", request)
    assert check.run_check(engine, box, draft["id"], "worker")
    with engine.connect() as conn:
        result = a.read_draft(conn, owner, draft["id"])
        assert result["result_code"] == "account_changed"
        assert (
            conn.scalar(
                select(t.runtime_account.c.credential_version).where(t.runtime_account.c.id == identity)
            )
            == "2"
        )
    assert replaced == [True]


def test_listing_api_key_sends_only_get_and_preserves_existing_models(engine, db, tmp_path, owner):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, "ok", secret) as (server, trust, seen):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        kwargs: dict[str, Any] = dict(
            trust=trust,
            resolver=lambda *_args, **_kw: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            draft = a.create_draft(conn, owner, form, secret)
        check.run_check(engine, box, draft["id"], "worker", **kwargs)
        with engine.begin() as conn:
            draft = a.read_draft(conn, owner, draft["id"])
            intent = a.save_draft(conn, owner, draft["id"], draft["revision"], draft["fingerprint"])
        a.process_save(engine, tmp_path, box, intent)
        with engine.begin() as conn:
            identity = conn.scalar(select(t.runtime_account.c.id))
            conn.execute(
                insert(t.runtime_account_model).values(
                    account_id=identity,
                    model="vanished",
                    status="available",
                    source="fake",
                    checked_at=func.now(),
                    allowed=True,
                )
            )
            conn.execute(delete(t.runtime_account_model).where(t.runtime_account_model.c.model == "large"))
            draft = a.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
        seen.clear()
        assert check.run_check(engine, box, draft["id"], "worker", **kwargs)
        assert seen == [("/v1/models", None)]
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.runtime_account_model.c.allowed).where(
                        t.runtime_account_model.c.model == "vanished"
                    )
                )
                is True
            )

        with engine.connect() as conn:
            fresh = conn.execute(
                select(t.runtime_account_model.c.status, t.runtime_account_model.c.allowed).where(
                    t.runtime_account_model.c.model == "large"
                )
            ).one()
            assert fresh == ("not_checked", False)


def test_listing_custom_provider_without_models_is_unsupported(tmp_path):
    secret = "fake-" + uuid4().hex
    with provider(tmp_path, "none", secret) as (server, trust, seen):
        form = {
            "provider": "openai",
            "custom_origin": f"https://provider.test:{server.server_port}",
            "api_path": "/v1",
            "auth_style": None,
        }
        with pytest.raises(check.CheckFailure, match="list_unsupported"):
            check._list_api(
                form,
                secret,
                {"lines": [], "models": []},
                trust=trust,
                limits=Limits(body=2 * 1024 * 1024, connect=5, idle=5, total=15),
                resolver=lambda *_args, **_kw: socket.getaddrinfo(
                    "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
                ),
            )
        assert seen == [("/v1/models", None)]


def test_listing_claude_login_is_unsupported_without_running_cli():
    with pytest.raises(check.CheckFailure, match="list_unsupported"):
        check._list_subscription(
            None,
            None,
            {"form": {"kind": "claude_login"}},
            {},
            docker=None,
            binaries=None,
            stop=threading.Event(),
            test_endpoint=None,
            network=None,
        )


def test_listing_codex_borrows_login_and_never_asks_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    loan = object()
    observed = []

    @contextlib.contextmanager
    def borrow(data_dir, account_id, run, **kwargs):
        assert account_id == "account" and kwargs["kind"] == "chatgpt" and kwargs["exclusive"]
        yield loan

    def list_cli(*args, **kwargs):
        observed.append(kwargs)
        return check.CliModels(code="ok", models=("one",))

    monkeypatch.setattr(check, "borrow_login", borrow)
    monkeypatch.setattr(check, "ask_model", list_cli)
    result = {"lines": [], "models": []}
    check._list_subscription(
        None,
        SimpleNamespace(data_dir=tmp_path),
        {"form": {"kind": "chatgpt"}, "account_id": "account"},
        result,
        docker=object(),
        binaries={"codex": lambda: object()},
        stop=threading.Event(),
        test_endpoint=None,
        network=None,
    )
    assert observed[0]["operation"] == "list_models" and observed[0]["loan"] is loan
    assert result["models"] == [{"model": "one", "status": "not_checked"}]


def test_new_account_allows_only_checked_defaults(engine, db, tmp_path, owner):
    secret = "fake-" + uuid4().hex
    box = WorkerBox(engine, tmp_path)
    with provider(tmp_path, "catalog", secret) as (server, trust, _):
        form = a.AccountForm(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            custom_origin=f"https://provider.test:{server.server_port}",
            api_path="/v1",
        )
        with engine.begin() as conn:
            draft = a.create_draft(conn, owner, form, secret)
        assert check.run_check(
            engine,
            box,
            draft["id"],
            "worker",
            trust=trust,
            resolver=lambda *_args, **_kw: socket.getaddrinfo(
                "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
            ),
        )
        with engine.begin() as conn:
            draft = a.read_draft(conn, owner, draft["id"])
            intent = a.save_draft(conn, owner, draft["id"], draft["revision"], draft["fingerprint"])
        assert a.process_save(engine, tmp_path, box, intent)
    rows = db.execute(
        select(
            t.runtime_account_model.c.model,
            t.runtime_account_model.c.status,
            t.runtime_account_model.c.allowed,
        )
    ).all()
    assert {r.model for r in rows if r.allowed} == {"small", "large"}
    assert all(r.status == "available" for r in rows if r.allowed)
    assert any(r.status == "not_checked" and not r.allowed for r in rows)


def test_allow_worker_reclaim_does_not_repeat_uncertain_call(engine, db, tmp_path, owner, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from tests.runtime.test_accounts import form, intend, passed

    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    now = datetime.now(UTC)
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        draft = a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
        conn.execute(
            insert(t.runtime_account_model).values(account_id=identity, model="unknown", allowed=False)
        )
        conn.execute(
            update(a.DRAFT)
            .where(a.DRAFT.c.id == draft["id"])
            .values(result={"lines": ["sent"], "models": [{"model": "unknown", "status": "not_checked"}]})
        )
        assert a.claim_draft(conn, draft["id"], "dead", now=now) is not None
        conn.execute(
            update(a.DRAFT)
            .where(a.DRAFT.c.id == draft["id"])
            .values(lease_expires_at=now - timedelta(seconds=1))
        )
    monkeypatch.setattr(check, "_check", lambda *_a, **_k: pytest.fail("sent twice"))
    assert check.run_check(engine, box, draft["id"], "next")
    with engine.connect() as conn:
        result = a.read_draft(conn, owner, draft["id"])
        assert result["result_code"] == "check_unknown"
        assert not conn.scalar(
            select(t.runtime_account_model.c.allowed).where(
                t.runtime_account_model.c.account_id == identity, t.runtime_account_model.c.model == "unknown"
            )
        )
    with engine.begin() as conn:
        restarted = a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
        assert restarted["state"] == "pending"


def test_allow_subscription_checks_exactly_one_requested_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    calls = []
    marker = []
    identity = uuid4().hex
    credentials(tmp_path / "runtime/accounts" / identity / "login")
    monkeypatch.setattr(
        check, "ask_model", lambda *args, **kwargs: calls.append(kwargs) or SimpleNamespace(code="ok")
    )
    claim = {
        "id": uuid4().hex,
        "account_id": identity,
        "purpose": "models",
        "form": {"kind": "claude_login", "models": ("small", "large")},
    }
    result = {"lines": [], "models": []}
    check.check_subscription(
        None,
        SimpleNamespace(data_dir=tmp_path),
        claim,
        result,
        docker=object(),
        binaries={"claude": lambda: object()},
        stop=threading.Event(),
        target="chosen",
        before_send=lambda: marker.append(True),
    )
    assert [call["model"] for call in calls] == ["chosen"]
    assert marker == [True]
    assert result["models"] == [{"model": "chosen", "status": "available"}]


def test_dead_listing_reclaims_lease_and_keeps_old_allowance(engine, db, tmp_path, owner, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from tests.runtime.test_accounts import form, intend, passed

    box = WorkerBox(engine, tmp_path)
    assert a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    now = datetime.now(UTC)
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        item = a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
        assert a.claim_draft(conn, item["id"], "dead", now=now) is not None
        conn.execute(
            update(a.DRAFT)
            .where(a.DRAFT.c.id == item["id"])
            .values(lease_expires_at=now - timedelta(seconds=1))
        )
    monkeypatch.setattr(
        check,
        "_list_api",
        lambda form, secret, result, **kwargs: result["models"].append(
            {"model": "new", "status": "not_checked"}
        ),
    )
    assert check.run_check(engine, box, item["id"], "next")
    with engine.connect() as conn:
        rows = {
            r.model: (r.status, r.allowed)
            for r in conn.execute(
                select(t.runtime_account_model).where(t.runtime_account_model.c.account_id == identity)
            )
        }
        assert rows["new"] == ("not_checked", False)
        assert rows["small"] == ("available", True)
        assert a.read_draft(conn, owner, item["id"])["result_code"] == "ok"
    with engine.begin() as conn:
        assert (
            a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")["state"]
            == "pending"
        )


@pytest.mark.parametrize("provider_name", ("anthropic", "openai"))
def test_allow_target_requires_nonempty_model_answer(monkeypatch, provider_name):
    form = {
        "provider": provider_name,
        "kind": "api_key",
        "custom_origin": None,
        "api_path": None,
        "auth_style": None,
        "models": ("small", "large"),
    }
    monkeypatch.setattr(
        check,
        "_request",
        lambda *_args, **_kwargs: (
            200,
            {"model": "target", "type": "message", "content": [], "object": "response", "output": []},
        ),
    )
    result = {"lines": [], "models": []}
    with pytest.raises(check.CheckFailure, match="protocol"):
        check._check(
            form,
            "fake-credential",
            result,
            trust=None,
            limits=Limits(),
            resolver=None,
            purpose="models",
            target="target",
        )
    assert not any(item["status"] == "available" for item in result["models"])


def test_allow_rejects_empty_text_block(monkeypatch):
    form = {
        "provider": "openai",
        "kind": "api_key",
        "custom_origin": None,
        "api_path": None,
        "auth_style": None,
        "models": ("small", "large"),
    }
    monkeypatch.setattr(
        check,
        "_request",
        lambda *_args, **_kwargs: (
            200,
            {
                "model": "target",
                "object": "response",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": ""}]}],
            },
        ),
    )
    with pytest.raises(check.CheckFailure, match="protocol"):
        check._check(
            form,
            "fake-credential",
            {"lines": [], "models": []},
            trust=None,
            limits=Limits(),
            resolver=None,
            purpose="models",
            target="target",
        )


def test_listing_saves_all_500_long_names(engine, db, tmp_path, owner, monkeypatch):
    from tests.runtime.test_accounts import form, intend, passed

    box = WorkerBox(engine, tmp_path)
    assert a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    names = tuple(f"{i:03d}" + "x" * 197 for i in range(500))
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        draft = a.create_draft(conn, owner, form(), None, account_id=identity, purpose="models")
    monkeypatch.setattr(
        check, "_request", lambda *_args, **_kwargs: (200, {"data": [{"id": name} for name in names]})
    )
    assert check.run_check(engine, box, draft["id"], "worker")
    with engine.connect() as conn:
        saved = set(
            conn.scalars(
                select(t.runtime_account_model.c.model).where(
                    t.runtime_account_model.c.account_id == identity
                )
            )
        )
        assert set(names) <= saved
