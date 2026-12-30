"""Dẫn PTY giả qua HTTP và kiểm cây tiến trình sau hủy/restart."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.runtime import account_signin as s
from aegisflow.runtime.account_cycle import SigninCycle
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.test_accounts import post
from tests.runtime.test_account_signin import login
from tests.runtime.test_signin_pty import eventually, fake

BASE = "/api/v1/accounts/signin"


def terminate_session(engine, client, headers, settings, tmp_path, database_url, monkeypatch, mode):
    WorkerBox(engine, settings.data_dir)
    response = post(client, headers, BASE, dict(cli="codex", label="Test"))
    assert response.status_code == 201
    item = response.json()["value"]
    path = BASE + "/" + item["id"]
    marker, gate = tmp_path / "pids", tmp_path / "release"
    binary = fake(
        tmp_path,
        f"""import os, time
from pathlib import Path
with open({str(marker)!r}, 'w') as f:
    f.write(str(os.getpid()) + '\\n'); f.flush()
    if os.fork() == 0:
        os.setsid(); f.write(str(os.getpid()) + '\\n'); f.flush()
        while True: time.sleep(1)
print('https://auth.openai.com/codex/device\\nABCD-12345', flush=True)
while not Path({str(gate)!r}).exists(): time.sleep(0.02)
Path(os.environ['CODEX_HOME'], 'auth.json').write_bytes({login()!r})
""",
    )
    if mode == "restart":
        program = """import sys
from pathlib import Path
from aegisflow.db.engine import make_engine
from aegisflow.runtime.account_cycle import SigninCycle
SigninCycle(make_engine(sys.argv[1]), Path(sys.argv[2]), None, Path(sys.argv[3]))(lambda: False)
"""
        process = subprocess.Popen(
            [sys.executable, "-c", program, database_url, str(settings.data_dir), str(binary)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            eventually(lambda: marker.exists() and len(marker.read_text().splitlines()) == 2)
            eventually(lambda: client.get(path).json()["state"] == "waiting")
        finally:
            process.kill()
            process.wait(timeout=5)
    else:
        checking, release, stop = Event(), Event(), Event()
        original = s.finish_signin

        def paused(*args, **kwargs):
            def checkpoint(point):
                if point == "target":
                    checking.set()
                    assert release.wait(timeout=8)

            return original(*args, **kwargs, checkpoint=checkpoint)

        if mode == "checking":
            monkeypatch.setattr(s, "finish_signin", paused)
        cycle = SigninCycle(engine, settings.data_dir, None, binary)
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(cycle, stop.is_set)
            try:
                eventually(lambda: marker.exists() and len(marker.read_text().splitlines()) == 2)
                eventually(lambda: client.get(path).json()["state"] == "waiting")
                if mode == "checking":
                    gate.touch()
                    assert checking.wait(timeout=8)
                current = client.get(path).json()
                assert current["state"] == mode
                assert current["accountId"] is None
                assert (settings.data_dir / "runtime/signin" / item["id"]).is_dir()
                response = post(
                    client,
                    headers,
                    path + "/cancel",
                    dict(revision=current["revision"]),
                    **{"If-Match": current["etag"]},
                )
                assert response.status_code == 200 and response.json()["value"]["state"] == "cancelled"
                release.set()
                assert work.result(timeout=8)
            finally:
                release.set()
                stop.set()
    pids = [int(pid) for pid in marker.read_text().splitlines()]
    assert len(pids) == 2
    eventually(lambda: all(not Path(f"/proc/{pid}").exists() for pid in pids))
    eventually(lambda: not (settings.data_dir / "runtime/signin" / item["id"]).exists())
    if mode == "restart":
        instant = datetime.fromisoformat(item["createdAt"]) + timedelta(seconds=30)
        for _ in range(2):
            s.recover_sessions(engine, settings.data_dir, now=instant)
        assert client.get(path).json()["state"] in ("failed", "expired")
    else:
        assert client.get(path).json()["state"] == "cancelled"
        with engine.connect() as conn:
            audits = conn.execute(select(t.audit_log).where(t.audit_log.c.actor_id.is_not(None))).all()
            assert [row.detail for row in audits] == [
                {"account": None, "started": item["id"]},
                {"cancelled": item["id"]},
            ]
    assert client.get(BASE + "/current").json() is None
    response = post(client, headers, BASE, dict(cli="claude", label="Next"))
    assert response.status_code == 201


def complete_signin(engine, client, signed_in, settings, tmp_path, caplog, monkeypatch, cli):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from aegisflow.api import account_signin as api
    from aegisflow.runtime.account_cycle import SigninCycle
    from tests.api.test_accounts import assert_no_secret
    from tests.runtime.test_account_signin import cli_script, login
    from tests.runtime.test_signin_pty import eventually, fake

    WorkerBox(engine, settings.data_dir)
    token = ("sk-ant-" + "oat01-" + uuid4().hex * 2).encode() if cli == "claude" else login()
    marker = token.decode() if cli == "claude" else json.loads(token)["tokens"]["refresh_token"]
    pasted = "pasted-" + uuid4().hex
    binary = cli_script(tmp_path, cli, token, pasted)
    gate = tmp_path / "release"
    if cli == "codex":
        binary = fake(
            tmp_path,
            binary.read_text()
            .split("\n", 1)[1]
            .replace(
                'Path(os.environ["CODEX_HOME"]',
                f"import time\nwhile not Path({str(gate)!r}).exists(): time.sleep(0.02)\n"
                'Path(os.environ["CODEX_HOME"]',
            ),
        )
    captured = []
    original = api.run_command

    def recording(ctx, operation, resource, body, *args, **kwargs):
        if operation.endswith("-code"):
            captured.append(body.model_dump(mode="json"))
        return original(ctx, operation, resource, body, *args, **kwargs)

    monkeypatch.setattr(api, "run_command", recording)
    responses = []
    account_id = None
    for index in range(3 if cli == "codex" else 1):
        headers = signed_in | {"Idempotency-Key": uuid4().hex}
        start_body = dict(cli=cli, label="Test", method="paste" if cli == "claude" else "device") | (
            {"accountId": account_id} if index == 2 else {}
        )
        response = client.post(BASE, json=start_body, headers=headers)
        responses.append(response)
        assert response.status_code == 201
        item = response.json()["value"]
        assert item["accountId"] == start_body.get("accountId")
        path = BASE + "/" + item["id"]
        cycle = SigninCycle(engine, settings.data_dir, binary, binary)
        stop = Event()

        def read(path=path):
            response = client.get(path)
            responses.append(response)
            assert response.status_code == 200
            return response.json()

        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(cycle, stop.is_set)
            try:
                eventually(lambda: read()["state"] == "waiting")
                current = read()
                assert current["accountId"] == start_body.get("accountId")
                assert current["link"].startswith(
                    "https://claude.ai/" if cli == "claude" else "https://auth.openai.com/"
                )
                if cli == "claude":
                    assert current["codeRequested"] and current["deviceCode"] is None
                    for code in ("wrong-" + uuid4().hex, pasted):
                        current = read()
                        response = post(
                            client,
                            signed_in,
                            path + "/code",
                            dict(revision=current["revision"], code=code),
                            **{"If-Match": current["etag"]},
                        )
                        responses.append(response)
                        assert response.status_code == 200
                        if code != pasted:
                            eventually(lambda: read()["resultCode"] == "code_rejected")
                            assert read()["codeRequested"]
                    replay = post(
                        client,
                        signed_in,
                        path + "/code",
                        dict(revision=current["revision"], code=pasted),
                        **{"If-Match": current["etag"]},
                    )
                    responses.append(replay)
                    assert replay.status_code == 412 and replay.json()["reload_url"] == path
                    assert captured and all(set(body) == {"revision"} for body in captured)
                else:
                    assert current["deviceCode"] == "ABCD-12345" and not current["codeRequested"]
                    gate.touch()
                assert work.result(timeout=10)
            finally:
                stop.set()
        current = read()
        assert current["state"] == "signed_in" and current["accountId"] is not None
        if account_id is not None:
            assert current["accountId"] == account_id
        account_id = current["accountId"]
        listing = client.get("/api/v1/accounts")
        responses.append(listing)
        assert [a["id"] for a in listing.json()["clis"][0 if cli == "claude" else 1]["accounts"]] == [
            account_id
        ]
        assert client.get(BASE + "/current").json() is None
        replay = client.post(BASE, json=start_body, headers=headers)
        responses.append(replay)
        assert replay.status_code == 201 and replay.json()["value"] == current
        changed = client.post(BASE, json=start_body | {"label": "Changed"}, headers=headers)
        responses.append(changed)
        assert changed.status_code == 409
        assert not (settings.data_dir / "runtime/signin" / item["id"]).exists()
        gate.unlink(missing_ok=True)
    assert_no_secret(engine, pasted, responses, caplog)
    assert_no_secret(engine, marker, responses, caplog)
    with engine.connect() as conn:
        audits = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "account.signin")).all()
        assert len(audits) == (4 if cli == "claude" else 6)
        assert sum(row.actor_id is not None for row in audits) == 3
        assert all(set(row.detail) <= {"started", "account", "codeSent"} for row in audits)
