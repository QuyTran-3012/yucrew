import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import insert, select

from aegisflow.bootstrap.worker import run_bootstrap
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import save_token
from aegisflow.delivery.github_api import GitHubClient
from tests.api.conftest import *  # noqa: F403
from tests.api.test_bootstrap_intents import agree, consent, enable


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.repo = None
        self.content = None
        self.commits = []
        self.lose = None
        self.create = True
        self.rate = False
        self.login = "Example"
        self.refusal = None

    def __call__(self, request):
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        assert method not in ("DELETE", "PATCH")
        if path == "/user":
            return httpx.Response(200, json={"login": self.login})
        if method == "POST":
            if self.refusal:
                return httpx.Response(self.refusal, json={})
            if self.rate:
                self.rate = False
                return httpx.Response(429, headers={"retry-after": "60"}, json={})
            data = json.loads(request.content)
            assert data["auto_init"] is False
            assert data["private"] is True
            if self.create:
                self.repo = dict(
                    id=123,
                    full_name="Example/demo",
                    default_branch="main",
                    visibility="private",
                    description=data["description"],
                )
            if self.lose == "repo":
                raise httpx.ReadError("lost")
            return httpx.Response(201, json=self.repo)
        if "/commits" in path:
            return httpx.Response(200 if self.commits else 409, json=self.commits or {})
        if "/contents/" in path:
            if method == "PUT":
                data = json.loads(request.content)
                assert "sha" not in data and data["branch"] == "main"
                self.content = base64.b64decode(data["content"])
                self.commits = [{"sha": "a" * 40}]
                if self.lose == "seed":
                    raise httpx.ReadError("lost")
                return httpx.Response(201, json={"commit": self.commits[0]})
            return (
                httpx.Response(404, json={})
                if self.content is None
                else httpx.Response(
                    200, json={"encoding": "base64", "content": base64.b64encode(self.content).decode()}
                )
            )
        return httpx.Response(404, json={}) if self.repo is None else httpx.Response(200, json=self.repo)


@pytest.fixture
def lab(client, signed_in, app, engine, tmp_path):
    enable(app)
    body = consent(client, signed_in)
    body["options"]["description"] = "probe-" + __import__("uuid").uuid4().hex
    target_body = {
        key: value for key, value in body.items() if key not in ("consentDigest", "allowedOperations")
    }
    body["consentDigest"] = client.post(
        "/api/v1/bootstrap/targets", json=target_body, headers=signed_in
    ).json()["consentDigest"]
    identifier = agree(client, signed_in, body).json()["value"]["intentId"]
    save_token(tmp_path, "bootstrap", "github" + "_pat_" + "x" * 30)
    fake = FakeGitHub()
    github = GitHubClient(
        tmp_path / "github/bootstrap/token", client=httpx.Client(transport=httpx.MockTransport(fake))
    )
    now = datetime(2030, 1, 1, tzinfo=UTC)

    def run(**kwargs):
        return run_bootstrap(
            engine,
            enabled=True,
            data_dir=tmp_path,
            github_for=lambda _: github,
            now=kwargs.pop("now", now),
            **kwargs,
        )

    def state():
        with engine.connect() as conn:
            return conn.execute(select(t.bootstrap_intent).where(t.bootstrap_intent.c.id == identifier)).one()

    yield fake, run, state, identifier, now
    assert all(method not in ("DELETE", "PATCH") for method, _ in fake.calls)
    github.client.close()


@pytest.mark.parametrize("organisation", [False, True])
def test_happy(lab, organisation, client):
    fake, run, state, identifier, _ = lab
    if organisation:
        fake.login = "Someone"
    for _ in range(4):
        run()
    assert state().status == "done"
    assert sum(method == "POST" for method, _ in fake.calls) == 1
    assert sum(method == "PUT" for method, _ in fake.calls) == 1
    assert ("POST", "/orgs/Example/repos" if organisation else "/user/repos") in fake.calls
    detail = client.get("/api/v1/bootstrap/intents/" + identifier).json()
    assert detail["repositoryUrl"] == "https://github.com/Example/demo"
    assert detail["seedCommit"] == "a" * 40


@pytest.mark.parametrize("created", [False, True])
def test_lost_repository(lab, created):
    fake, run, state, _, now = lab
    fake.lose, fake.create = "repo", created
    run()
    for seconds in (1, 31, 61, 91, 121):
        run(now=now + timedelta(seconds=seconds))
    assert state().status == ("done" if created else "stopped")
    assert state().stop_code == (None if created else "create_lost")
    assert sum(method == "POST" for method, _ in fake.calls) == 1


def test_lost_seed(lab):
    fake, run, state, _, _ = lab
    run()
    fake.lose = "seed"
    run()
    run()
    assert state().status == "done"
    assert sum(method == "PUT" for method, _ in fake.calls) == 1


@pytest.mark.parametrize("paused", [False, True])
def test_off_and_paused(lab, engine, tmp_path, paused):
    fake, _, state, _, _ = lab
    if paused:
        with engine.begin() as conn:
            conn.execute(insert(t.service_state).values(paused=True))
    assert not run_bootstrap(
        engine, enabled=paused, data_dir=tmp_path, github_for=lambda _: pytest.fail("disabled client")
    )
    assert fake.calls == [] and state().status == "agreed"


def test_rate_limit_and_missing_credential(lab, tmp_path):
    fake, run, state, _, now = lab
    token = tmp_path / "github/bootstrap/token"
    token.unlink()
    run()
    assert state().stop_code == "credential_missing" and fake.calls == []
    save_token(tmp_path, "bootstrap", "github" + "_pat_" + "x" * 30)
    fake.rate = True
    run()
    run(now=now + timedelta(seconds=59))
    assert sum(m == "POST" for m, _ in fake.calls) == 1
    run(now=now + timedelta(seconds=60))
    run(now=now + timedelta(seconds=60))
    assert state().status == "done"
    assert sum(m == "POST" for m, _ in fake.calls) == 2


@pytest.mark.parametrize(
    "change,code",
    [
        ("full_name", "repository_changed"),
        ("id", "repository_changed"),
        ("visibility", "repository_changed"),
        ("default_branch", "branch_mismatch"),
        ("file", "seed_conflict"),
    ],
)
def test_repository_or_seed_changed(lab, change, code):
    fake, run, state, _, _ = lab
    run()
    if change == "file":
        fake.content = b"foreign"
        fake.commits = [{"sha": "b" * 40}]
    else:
        fake.repo[change] = {
            "full_name": "Example/renamed",
            "id": 456,
            "visibility": "public",
            "default_branch": "other",
        }[change]
    run()
    assert state().stop_code == code
    if change != "default_branch":
        assert all(m != "PUT" for m, _ in fake.calls)


def _crash_process(url, token, snapshot, point, now, sender):
    import os

    from aegisflow.bootstrap import worker
    from aegisflow.db.engine import make_engine
    from aegisflow.delivery import github_bootstrap as gh

    engine = make_engine(url)
    fake = FakeGitHub()
    fake.__dict__.update(snapshot)
    github = GitHubClient(
        token / "github/bootstrap/token", client=httpx.Client(transport=httpx.MockTransport(fake))
    )

    def die():
        sender.send(fake.__dict__)
        os._exit(71)

    original = gh.create_seed if point.startswith("seed") else gh.create_repository

    def crash(*args, **kwargs):
        if point in ("posted", "seed_put"):
            original(*args, **kwargs)
        die()

    patch = pytest.MonkeyPatch()
    if point == "confirmed":
        original_save = worker._save

        def save(*args, **kwargs):
            original_save(*args, **kwargs)
            if kwargs.get("operation") == "confirmed":
                die()

        patch.setattr(worker, "_save", save)
    elif point.startswith("seed"):
        patch.setattr(gh, "create_seed", crash)
    else:
        patch.setattr(gh, "create_repository", crash)
    run_bootstrap(engine, enabled=True, data_dir=token, github_for=lambda _: github, now=now)


@pytest.mark.parametrize("point", ["intended", "posted", "confirmed", "seed_intended", "seed_put"])
def test_crash_boundaries_reconcile_without_second_effect(lab, engine, tmp_path, point):
    import multiprocessing

    fake, run, state, _, now = lab
    if point.startswith("seed"):
        run()
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_crash_process, args=(str(engine.url), tmp_path, fake.__dict__, point, now, sender)
    )
    process.start()
    sender.close()
    try:
        assert receiver.poll(20), "crash boundary not reached"
        fake.__dict__.update(receiver.recv())
        process.join(timeout=20)
        assert process.exitcode == 71
    finally:
        receiver.close()
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
    for seconds in (1, 31, 61, 91, 121):
        run(now=now + timedelta(seconds=seconds))
    assert state().status == ("stopped" if point in ("intended", "seed_intended") else "done")
    assert sum(m == "POST" for m, _ in fake.calls) <= 1
    assert sum(m == "PUT" for m, _ in fake.calls) <= 1


def test_foreign_repository_and_clear_refusal(lab):
    fake, run, state, _, _ = lab
    fake.lose = "repo"
    run()
    fake.repo["description"] = "foreign"
    run()
    assert state().stop_code == "name_conflict"
    assert sum(m == "POST" for m, _ in fake.calls) == 1


def test_two_workers_real_connections(lab, engine):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import event

    fake, run, _, _, _ = lab
    barrier = threading.Barrier(2, timeout=10)
    connections = set()

    def sync(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT pg_try_advisory_lock"):
            connections.add(id(conn.connection.driver_connection))
            barrier.wait()

    event.listen(engine, "before_cursor_execute", sync)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", sync)
    assert any(results) and len(connections) == 2
    assert sum(m == "POST" for m, _ in fake.calls) == 1


def test_terminal_bootstrap_token_is_reconciled_with_unknown_date(engine, db, tmp_path):
    from aegisflow.db import tables as t

    save_token(tmp_path, "bootstrap", "github" + "_pat_" + "x" * 30)
    assert not run_bootstrap(
        engine,
        enabled=False,
        data_dir=tmp_path,
        github_for=lambda _: pytest.fail("GitHub called during reconciliation"),
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.bootstrap_token)).mappings().one()
        assert row["stored"] is True
        assert row["stored_at"] is None
        assert row["result_code"] == "not_checked"


def test_untrusted_errors_never_reach_metadata(lab, tmp_path, engine, caplog, client):
    fake, run, state, identifier, _ = lab
    secret = state().options["description"]
    save_token(tmp_path, "bootstrap", "github" + "_pat_" + secret)

    def refuse(request):
        fake.calls.append((request.method, request.url.path))
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "Example"})
        return httpx.Response(403, json={"message": secret})

    github = GitHubClient(
        tmp_path / "github/bootstrap/token", client=httpx.Client(transport=httpx.MockTransport(refuse))
    )
    from aegisflow.bootstrap.worker import run_bootstrap

    run_bootstrap(engine, enabled=True, data_dir=tmp_path, github_for=lambda _: github)
    github.client.close()
    assert state().stop_code == "auth_failed"
    with engine.connect() as conn:
        metadata = str(conn.execute(select(t.bootstrap_operation)).all()) + str(
            conn.execute(select(t.audit_log)).all()
        )
    response = client.get("/api/v1/bootstrap/intents/" + identifier)
    clean = secret not in metadata + caplog.text + response.text
    assert clean


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "auth_failed"),
        (403, "auth_failed"),
        (422, "target_refused"),
        (409, "create_lost"),
        (404, "target_refused"),
    ],
)
def test_refusal_never_reposts(lab, tmp_path, engine, status, code):
    fake, _, state, _, now = lab

    def respond(request):
        fake.calls.append((request.method, request.url.path))
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "Example"})
        return httpx.Response(status if request.method == "POST" else 404, json={})

    github = GitHubClient(
        tmp_path / "github/bootstrap/token", client=httpx.Client(transport=httpx.MockTransport(respond))
    )
    for seconds in (0, 1, 31, 61, 91):
        run_bootstrap(
            engine,
            enabled=True,
            data_dir=tmp_path,
            github_for=lambda _: github,
            now=now + timedelta(seconds=seconds),
        )
    github.client.close()
    assert state().stop_code == code
    assert sum(m == "POST" for m, _ in fake.calls) == 1


def test_pause_rechecked_before_intended(lab, engine, tmp_path):
    fake, _, state, _, _ = lab

    def pause(token):
        with engine.begin() as conn:
            conn.execute(insert(t.service_state).values(paused=True))
        return GitHubClient(token, client=httpx.Client(transport=httpx.MockTransport(fake)))

    run_bootstrap(engine, enabled=True, data_dir=tmp_path, github_for=pause)
    assert fake.calls == [] and state().status == "agreed"
    with engine.connect() as conn:
        assert conn.execute(select(t.bootstrap_operation)).first() is None


def test_seed_digest_changed_has_no_call(lab, monkeypatch):
    fake, run, state, _, _ = lab
    monkeypatch.setattr("aegisflow.bootstrap.worker.seed", lambda *args: ("README.md", "changed"))
    run()
    assert fake.calls == [] and state().stop_code == "consent_changed"


def test_lost_seed_empty_three_spaced_reads(lab):
    fake, run, state, _, now = lab
    run()
    fake.lose = "seed"
    run()
    fake.content, fake.commits = None, []
    for seconds in (1, 2, 30):
        run(now=now + timedelta(seconds=seconds))
    assert state().status == "active"
    run(now=now + timedelta(seconds=31))
    assert state().status == "active"
    run(now=now + timedelta(seconds=61))
    assert state().stop_code == "seed_lost"
    assert sum(m == "PUT" for m, _ in fake.calls) == 1


def test_confirmed_seed_survives_failed_branch_read(lab, monkeypatch, engine):
    from aegisflow.delivery import github_bootstrap as gh
    from aegisflow.delivery.github_api import GitHubFailed

    fake, run, state, _, _ = lab
    run()
    original = gh.repository

    def read(*args, **kwargs):
        if fake.commits:
            raise GitHubFailed("rate_limited", 60)
        return original(*args, **kwargs)

    monkeypatch.setattr(gh, "repository", read)
    run()
    with engine.connect() as conn:
        op = conn.execute(
            select(t.bootstrap_operation).where(t.bootstrap_operation.c.kind == "create_seed")
        ).one()
        assert op.status == "confirmed" and op.receipt["commit_sha"] == "a" * 40
    monkeypatch.undo()
    run()
    assert state().status == "done"


@pytest.mark.parametrize("ours", [False, True])
def test_422_reads_once_and_adopts_only_our_marker(lab, ours):
    fake, run, state, identifier, _ = lab
    fake.refusal = 422
    fake.repo = dict(
        id=123,
        full_name="Example/demo",
        visibility="private",
        default_branch="main",
        description=f"aegisflow:{identifier}" if ours else "foreign",
    )
    run()
    assert sum(m == "POST" for m, _ in fake.calls) == 1
    assert fake.calls.count(("GET", "/repos/Example/demo")) == 1
    assert state().stop_code == (None if ours else "name_conflict")
    if ours:
        run()
        assert state().status == "done"


@pytest.mark.parametrize("change", ["content", "history"])
def test_lost_seed_conflicting_evidence_stops(lab, change):
    fake, run, state, _, _ = lab
    run()
    fake.lose = "seed"
    run()
    if change == "content":
        fake.content = b"foreign"
    else:
        fake.commits.append({"sha": "b" * 40})
    run()
    assert state().stop_code == "seed_conflict"
    assert sum(m == "PUT" for m, _ in fake.calls) == 1


def test_reconciliation_reads_default_branch_after_seed_evidence(lab, monkeypatch):
    from aegisflow.delivery import github_bootstrap as gh

    fake, run, state, _, _ = lab
    run()
    fake.lose = "seed"
    run()
    original = gh.file_bytes

    def changed(*args, **kwargs):
        content = original(*args, **kwargs)
        fake.repo["default_branch"] = "other"
        return content

    monkeypatch.setattr(gh, "file_bytes", changed)
    run()
    assert state().stop_code == "branch_mismatch"


def test_nothing_to_do_never_asks_for_another_round(lab, tmp_path):
    """Worker gọi lại ngay khi nhận True: thiếu token hoặc GitHub lỗi mà trả True là vòng lặp nóng."""
    fake, run, state, _, now = lab
    (tmp_path / "github/bootstrap/token").unlink()
    assert not run() and not run()
    assert state().stop_code == "credential_missing" and not fake.calls
    save_token(tmp_path, "bootstrap", "github" + "_pat_" + "x" * 30)

    waiting = {}
    answer, down = fake.__class__.__call__, [True]

    def flaky(self, request):
        if down[0]:
            self.calls.append((request.method, request.url.path))
            return httpx.Response(503, json={})
        return answer(self, request)

    fake.__class__.__call__ = flaky
    try:
        assert not run(waiting=waiting)
        assert fake.calls == [("GET", "/user")]
        # Chưa ghi ý định thì không có gì phải đối soát, và chưa tới hạn thì không gọi thêm.
        assert state().status == "agreed"
        assert not run(waiting=waiting, now=now + timedelta(seconds=29))
        assert len(fake.calls) == 1
        down[0] = False
        for seconds in (30, 31, 32):
            run(waiting=waiting, now=now + timedelta(seconds=seconds))
        assert state().status == "done"
        assert not run(waiting=waiting)
    finally:
        fake.__class__.__call__ = answer


def test_history_without_target_branch_stops(lab, monkeypatch):
    from aegisflow.bootstrap import worker
    from aegisflow.delivery.github_api import GitHubFailed

    fake, run, state, _, _ = lab
    run()

    def missing(*_):
        raise GitHubFailed("not_found")

    monkeypatch.setattr(worker.gh, "commits", missing)
    run()
    assert state().stop_code == "seed_conflict"
    assert all(method != "PUT" for method, _ in fake.calls)
