"""Hai request cùng sống, mỗi bên chạy CLI thật (model giả) và đang chờ giữa lượt."""

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from aegisflow.runtime.codex_driver import find_codex_binary
from aegisflow.runtime.network import Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.process import find
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec
from tests.runtime.test_controller import broker_for, make_session, real_binary, run_cli, start_stub

# Dò trong container: đọc, thấy tên trong thư mục, và ghi (chỉ khi được yêu cầu).
PROBE = """
import hashlib,json,os,sys
def look(path,write):
 try: data=hashlib.sha256(open(path,'rb').read()).hexdigest()
 except OSError: data=None
 try: listed=os.path.basename(path) in os.listdir(os.path.dirname(path))
 except OSError: listed=False
 written=False
 if write is not None:
  try:
   os.makedirs(os.path.dirname(path),exist_ok=True)
   with open(path,'w') as f: f.write(write)
   written=True
  except OSError: pass
 return [data,listed,written]
paths,write=json.loads(sys.argv[1])
print(json.dumps([look(p,write) for p in paths]))
"""
# Đi hết hệ thống file: tên chứa mã request, và nội dung canary trong file nhỏ (kể cả /proc environ).
WALK = """
import glob,hashlib,json,os,re,signal,stat,sys
signal.alarm(25)
needle=sys.argv[1]; names=[]; found=set()
def read(path):
 try:
  fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
  with os.fdopen(fd,'rb') as f:
   if not stat.S_ISREG(os.fstat(fd).st_mode): return
   found.update(hashlib.sha256(v).hexdigest() for v in re.findall(rb'canary-[0-9a-f]{32}',f.read(1<<20)))
 except (OSError,ValueError): pass
for root,dirs,files in os.walk('/'):
 if root=='/': dirs[:]=[d for d in dirs if d not in ('proc','sys')]
 for name in dirs+files:
  if needle in name: names.append(os.path.join(root,name))
 for name in files:
  path=os.path.join(root,name)
  if path!='/opt/cli/cli' and not path.startswith(('/usr/','/lib')): read(path)
for path in glob.glob('/proc/[0-9]*/environ'): read(path)
print(json.dumps([names,sorted(found)]))
"""


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def probe(docker, container, paths, write=None):
    assert container in docker.owned("container")
    out = docker.run("exec", container, "python", "-c", PROBE, json.dumps([paths, write])).stdout
    return json.loads(out)


def walk(docker, container, needle):
    assert container in docker.owned("container")
    return json.loads(docker.run("exec", container, "python", "-c", WALK, needle, timeout=30).stdout)


def _binary(cli, root) -> BinaryIdentity:
    if cli == "claude":
        return real_binary(root)
    path = os.environ.get("YUCREW_CONFORMANCE_CLI") or shutil.which("codex")
    if path is None:
        pytest.skip("Không có Codex CLI")
    target = root / "codex"
    shutil.copyfile(find_codex_binary(Path(path)), target)
    target.chmod(0o700)
    return BinaryIdentity(
        path=str(target), sha256=hashlib.sha256(target.read_bytes()).hexdigest(), version="test"
    )


@pytest.fixture(scope="module", params=("claude", "codex"))
def two_requests(request, docker, image):
    cli = request.param
    data = Path(tempfile.mkdtemp(prefix=".pair-", dir=Path.cwd()))
    cases: list[SimpleNamespace] = []

    def create(index):
        item = SimpleNamespace(cli=cli, request_id=uuid4().hex, stop=threading.Event(), outcome=[])
        cases.append(item)
        item.net = RequestNetwork(
            docker, item.request_id, (Allow(host="allowed.invalid", port=80),), pool=NetworkPool()
        ).start()
        item.database = item.net.add_database()
        item.stub_root = data / f"stub-{index}"
        item.stub_root.mkdir()
        # Hai CLI dùng API key và mạng riêng của lượt.
        changes = {"cli": "codex", "model": "fake"} if cli == "codex" else {"credential": "api_key"}
        session = make_session(
            data,
            binary,
            request_id=item.request_id,
            network=item.net.internal,
            proxy_url=item.net.proxy_url,
            relay_url="http://model:8080",
            token_path=item.stub_root / "token",
            timeout_s=900,
            **changes,
        )
        token = item.stub_root / "token"
        token.write_text("fake-" + uuid4().hex)
        token.chmod(0o600)
        item.session = session
        volume = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
        grant = Grant(
            install_id=docker.install_id,
            attempt_id=session.attempt_id,
            request_id=item.request_id,
            generation=1,
            policy_epoch=1,
            writable=False,  # lượt chỉ đọc có cache ghi /build riêng
        )
        spec = build_spec(grant, Snapshot(volume=volume, tree_digest="a" * 64), Limits(), image=image)
        item.sandbox = Sandbox.start(docker, spec)
        read = {"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}}
        env = {"TURNS": json.dumps([read, {"hang": True}])} if cli == "codex" else {"STALL": "1"}
        script = "stub_responses.py" if cli == "codex" else "stub_model.py"
        item.stub = start_stub(docker, image, item.stub_root, item.net.internal, script_name=script, **env)
        broker = broker_for(session, item.sandbox)
        item.thread = threading.Thread(
            target=lambda: item.outcome.append(
                run_cli(docker, session, broker, stop=item.stop, on_started=lambda *_: None)
            )
        )
        item.thread.start()

    try:
        binary = _binary(cli, data)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(create, range(2)))
        deadline = time.monotonic() + 90
        while not all((item.stub_root / "turn-two").exists() for item in cases):
            assert all(item.thread.is_alive() for item in cases) and time.monotonic() < deadline
            time.sleep(0.05)
        for item in cases:
            found = [i for i in find(docker, item.session.attempt_id) if i.container_id]
            boxes = {item.sandbox.container, item.stub}
            (item.controller,) = (i.container_id for i in found if i.container_id not in boxes)
        yield tuple(cases)
    finally:
        for item in cases:
            if hasattr(item, "stub_root"):
                (item.stub_root / "release").touch()
            item.stop.set()
            if hasattr(item, "thread"):
                item.thread.join(40)
        try:
            for item in cases:
                if hasattr(item, "stub"):
                    docker.run("rm", "-f", item.stub, check=False)
                if hasattr(item, "sandbox"):
                    item.sandbox.close()
                RequestNetwork.sweep(docker, item.request_id)
        finally:
            shutil.rmtree(data)
