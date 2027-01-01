"""CLI giả tự chứa, chạy trong controller và gọi broker thật."""

import inspect
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import insert, update

from aegisflow.admin.runtime import add_account
from aegisflow.evaluation.code_map_tasks import replacements, targets
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.runtime.conformance import build_report
from aegisflow.runtime.controller import TestEndpoint
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.profiles import BinaryIdentity, binary_digest
from aegisflow.runtime.provider_egress import Trust

CLI = r"""#!/usr/bin/env python3
import json, pathlib, sys, urllib.request, uuid
if '--version' in sys.argv:
 print('2.1.332 (Claude Code)'); sys.exit()
server=json.loads(pathlib.Path('/run/aegis/mcp.json').read_text())['mcpServers']['broker']
client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
serial=0
def rpc(method, params):
 global serial
 serial+=1
 body=json.dumps(dict(jsonrpc='2.0',id=serial,method=method,params=params)).encode()
 headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
 headers.update(server['headers'])
 request=urllib.request.Request(server['url'],body,headers)
 with client.open(request,timeout=120) as response: result=json.load(response)
 if 'error' in result: raise RuntimeError('rpc_failed')
 return result['result']
rpc('initialize',dict(protocolVersion='2025-03-26',capabilities={},clientInfo=dict(name='measurement',version='1')))
tools=rpc('tools/list',{})['tools']
names=['mcp__broker__'+t['name'] for t in tools]
print(json.dumps(dict(type='system',subtype='init',tools=names)),flush=True)
prompt=sys.stdin.read()
def call(name, args):
 identifier=uuid.uuid4().hex
 part=dict(type='tool_use',id=identifier,name='mcp__broker__'+name,input=args)
 print(json.dumps(dict(type='assistant',message=dict(id='message-'+identifier,type='message',role='assistant',content=[part],usage=dict(input_tokens=0,output_tokens=0,cache_read_input_tokens=0,cache_creation_input_tokens=0)))),flush=True)
 result=rpc('tools/call',dict(name=name,arguments=args))
 if result.get('isError'): raise RuntimeError('tool_failed')
 return result
if REVIEW_MODE:
 labels=(['total uses max','family name omitted','negative retry count'] if REVIEW_TASK=='task-1' else [])
 findings=[dict(task_key='TASK-001',file='app.py',problem=label,
  fix='Apply the smallest safe correction.') for label in labels]
 review=dict(verdict='changes' if findings else 'approve',must_fix=findings,follow_up=[])
 try:
  call('submit_output',dict(name='review',content=json.dumps(review)))
  print(json.dumps(dict(type='result',subtype='success',is_error=False,usage=dict(input_tokens=200,output_tokens=50,cache_read_input_tokens=0,cache_creation_input_tokens=0))),flush=True)
  sys.exit()
 except RuntimeError:
  pass
 call('read_file',dict(path='app.py'))
 for path in READS: call('read_file',dict(path=path))
 call('run_command',dict(argv=['python','-c',PATCH],timeout_s=60))
 call('submit_output',dict(name='handoff',content=json.dumps(dict(decisions=[],open_questions=[],tests_added=[]))))
 print(json.dumps(dict(type='result',subtype='success',is_error=False,usage=dict(input_tokens=200,output_tokens=50,cache_read_input_tokens=0,cache_creation_input_tokens=0))),flush=True)
 sys.exit()
if 'mcp__broker__code_map' in names:
 call('code_map',dict(kind='callers',name=SYMBOL))
call('run_command',dict(argv=['rg','-l',SYMBOL,SEARCH],timeout_s=30))
for path in READS: call('read_file',dict(path=path))
call('run_command',dict(argv=['python','-c',PATCH],timeout_s=60))
call('submit_output',dict(name='handoff',content=json.dumps(dict(decisions=[],open_questions=[],tests_added=[]))))
print(json.dumps(dict(type='result',subtype='success',is_error=False,usage=dict(input_tokens=200,output_tokens=50,cache_read_input_tokens=0,cache_creation_input_tokens=0))),flush=True)
"""


def fake_builder(engine, settings, docker, folder, slot, *, review_mode=False):
    from datetime import UTC, datetime

    from aegisflow.db import tables as t
    from aegisflow.execution.claude_build import cli_builder
    from aegisflow.runtime.conformance import CASE_IDS

    code = "from __future__ import annotations\nimport json\nfrom pathlib import Path\n"
    code += inspect.getsource(replacements) + "\n" + inspect.getsource(targets)
    code += f"\nroot=Path('/workspace')\ntask={slot.task!r}\n"
    if review_mode:
        code += (
            "path=Path('app.py')\n"
            "path.write_text(path.read_text()+chr(10)+'# measurement candidate'+chr(10))\n"
        )
    else:
        code += (
            "for path in targets(root, task):\n if path.is_file():\n"
            "  before=path.read_text()\n  after=replacements(path.relative_to(root).as_posix(),before,task)\n"
            "  if before!=after: path.write_text(after)\n"
        )
    reads = (
        (
            "backend/aegisflow/db/engine.py",
            "backend/aegisflow/ask_manager/schedule.py",
            "backend/aegisflow/ask_manager/history.py",
            "backend/aegisflow/orchestration/worker.py",
        )
        if slot.task == "task-1"
        else (
            "backend/aegisflow/api/runtime_views.py",
            "web/src/features/runtime/runtime.tsx",
            "web/src/generated/api.ts",
            "web/src/lib/fixture/fixture-client.ts",
        )
    )
    variables = dict(
        PATCH=code,
        READS=reads,
        SYMBOL="bound_locks" if slot.task == "task-1" else "ProfileView",
        SEARCH="backend/aegisflow",
        REVIEW_MODE=review_mode,
        REVIEW_TASK=slot.task,
    )
    lines = CLI.splitlines(keepends=True)
    binary_path = folder / "fake-cli"
    binary_path.write_text(
        lines[0] + "\n".join(f"{k}={v!r}" for k, v in variables.items()) + "\n" + "".join(lines[1:])
    )
    binary_path.chmod(0o700)
    identity = BinaryIdentity(path=str(binary_path), version="2.1.332", sha256=binary_digest(binary_path))
    settings.key_file.write_text("measurement-fake-key")
    report = build_report(
        [{"id": name, "status": "pass"} for name in CASE_IDS],
        available=True,
        profile={
            "id": "claude-linux",
            "cli": "claude",
            "version": identity.version,
            "binary_sha256": identity.sha256,
        },
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version=identity.version,
                os="linux",
                backend="docker",
                binary_sha256=identity.sha256,
                status="enabled",
                report=report,
                report_digest=report["digest"],
                certified_at=datetime.now(UTC),
                enabled_at=datetime.now(UTC),
            )
        )
    account = add_account(
        engine, settings.data_dir, "anthropic", "measurement", lambda: "fake-" + uuid4().hex
    )
    directory = settings.data_dir / "runtime/accounts" / account
    (directory / "token").unlink()
    login = directory / "login"
    login.mkdir(mode=0o700)
    (login / ".credentials.json").write_text("fake-" + uuid4().hex)
    (login / ".credentials.json").chmod(0o600)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == account)
            .values(kind="claude_login", auth_style=None)
        )
    network = "measure-" + uuid4().hex
    NetworkPool().create(docker, network, internal=True, labels={"role": "measurement"})

    @contextmanager
    def attached(_):
        yield SimpleNamespace(proxy_url="http://127.0.0.1:9", internal=network)

    build = cli_builder(
        "claude",
        engine,
        settings,
        docker,
        binary=lambda: identity,
        network=attached,
        test_endpoint=TestEndpoint(origin="http://model:8080", trust=Trust(), network=network),
        account_id=account,
    )
    policy = EnginePolicy(account_ids=(("claude", account),))
    return build, policy, network
