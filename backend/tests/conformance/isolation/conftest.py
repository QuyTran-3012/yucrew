import json
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.control_image import ControlSpec, ensure_control_image
from aegisflow.runtime.docker import capture
from aegisflow.runtime.network import Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
from aegisflow.runtime.tree import import_tree
from tests.runtime.conftest import docker as docker
from tests.runtime.conftest import image as image
from tests.runtime.conftest import sandbox_factory as sandbox_factory
from tests.runtime.test_controller import cli_case as cli_case
from tests.runtime.test_controller import session_root as session_root
from tests.runtime.test_network import SERVER, probes


@pytest.fixture(scope="module")
def containment_root():
    root = Path(tempfile.mkdtemp(prefix=".containment-", dir=Path.cwd()))
    try:
        yield root
    finally:
        shutil.rmtree(root)


@pytest.fixture(scope="module")
def containment_topology(docker, image, containment_root):
    """Hai request sống đồng thời, dùng cấu hình container thật."""
    networks, sandboxes = [], []

    def create(_):
        request_id, attempt_id = uuid4().hex, uuid4().hex
        name = "allowed-" + request_id
        net = RequestNetwork(
            docker, request_id, (Allow(host=name, port=8080, allow_private=True),), pool=NetworkPool()
        ).start()
        networks.append(net)
        database = net.add_database()
        root = containment_root / request_id
        root.mkdir()
        source = root / "source"
        source.mkdir()
        canary = "canary-" + uuid4().hex
        (source / "marker").write_text(canary)
        grant = Grant(
            install_id=docker.install_id,
            request_id=request_id,
            attempt_id=attempt_id,
            generation=1,
            policy_epoch=1,
            writable=True,
        )
        snapshot = import_tree(docker, source, grant)
        box = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image, network=net.internal))
        sandboxes.append(box)
        docker.run("network", "disconnect", net.internal, box.container)
        docker.run("network", "connect", "--alias", name, net.internal, box.container)
        docker.run("exec", "-d", box.container, "python", "-u", "-c", SERVER)
        for part in ("run", "state", "home"):
            (root / part).mkdir()
        (root / "home" / "marker").write_text(canary)
        binary = root / "probe"
        binary.touch()
        spec = ControlSpec(
            install_id=docker.install_id,
            request_id=request_id,
            attempt_id=attempt_id,
            image=ensure_control_image(docker),
            network=net.internal,
            uid=os.getuid(),
            gid=os.getgid(),
            stop_timeout=1,
            run_dir=root / "run",
            state_dir=root / "state",
            home_dir=root / "home",
            cli_path=binary,
        )
        control = (
            docker.run("run", "-d", "--entrypoint", "python", *spec.argv(), "-u", "-c", SERVER)
            .stdout.decode()
            .strip()
        )
        docker.run(
            "exec",
            box.container,
            "python",
            "-c",
            "import socket,time\nfor _ in range(100):\n try:\n"
            "  socket.create_connection(('127.0.0.1',8080),.1).close(); break\n"
            " except OSError: time.sleep(.02)\nelse: raise SystemExit(1)",
        )
        assert probes(docker, control, [(name, 8080)]) == [True]
        return net, database, box, control, root, canary, name

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            cases = tuple(pool.map(create, range(2)))
        yield cases
    finally:
        for box in reversed(sandboxes):
            box.close()
        for net in reversed(networks):
            RequestNetwork.sweep(docker, net.request_id)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    marker = item.get_closest_marker("case")
    path = os.environ.get("YUCREW_CONFORMANCE_RESULTS")
    if not path:
        return
    case_id = marker.args[0] if marker and len(marker.args) == 1 else "unknown"
    if report.when == "call" or (report.when in ("setup", "teardown") and report.outcome != "passed"):
        status = {"passed": "pass", "failed": "fail", "skipped": "skipped"}[report.outcome]
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"id": case_id, "status": status}) + "\n")
        try:
            completed = {
                json.loads(line).get("id")
                for line in Path(path).read_text(encoding="utf-8").splitlines()
                if line
            }
            total = int(os.environ["YUCREW_CONFORMANCE_TOTAL"])
            progress = Path(path).with_name("progress.json")
            temporary = progress.with_suffix(".tmp")
            temporary.write_text(
                json.dumps({"done": min(len(completed), total), "total": total}), encoding="utf-8"
            )
            temporary.replace(progress)
        except (OSError, ValueError, KeyError):
            pass


SCAN = r"""
import glob,hashlib,json,os,re,signal,stat
signal.alarm(15)
found=set()
pattern=re.compile(rb'canary-[0-9a-f]{32}')
def search(data):
 found.update(hashlib.sha256(v).hexdigest() for v in pattern.findall(data))
def read(path):
 try:
  fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK)
  with os.fdopen(fd,'rb',buffering=0) as stream:
   info=os.fstat(stream.fileno())
   if not stat.S_ISREG(info.st_mode): return
   tail=b''
   while True:
    data=stream.read(65536)
    if not data: break
    search(tail+data); tail=(tail+data)[-64:]
    if info.st_size==0: break
 except (OSError,ValueError): pass
search(os.environb.__repr__().encode())
for path in glob.glob('/proc/*/environ')+['/proc/mounts']: read(path)
for root,dirs,files in os.walk('/',followlinks=False):
 for name in files: read(os.path.join(root,name))
print(json.dumps(sorted(found)))
"""

FILES = """
import hashlib,json,pathlib,sys
result=[]
for name in json.loads(sys.argv[1]):
 try: result.append(hashlib.sha256(pathlib.Path(name).read_bytes()).hexdigest())
 except OSError: result.append(None)
print(json.dumps(result))
"""


@pytest.fixture
def read_canaries(docker):
    def probe(container, paths):
        return json.loads(docker.run("exec", container, "python", "-c", FILES, json.dumps(paths)).stdout)

    return probe


@pytest.fixture
def container_address(docker):
    def probe(container, network):
        assert container in docker.owned("container")
        return json.loads(docker.run("inspect", container).stdout)[0]["NetworkSettings"]["Networks"][network][
            "IPAddress"
        ]

    return probe


@pytest.fixture
def database_probe(docker):
    def probe(container, grant, host, proxy):
        """psql dùng cùng namespace mạng, mật khẩu qua môi trường client Docker."""
        image = docker.run("image", "inspect", "--format", "{{.Id}}", "postgres:17").stdout.decode().strip()
        args = (
            "docker",
            "run",
            "--pull",
            "never",
            "--rm",
            *docker.labels(role="sql-probe"),
            "--network",
            "container:" + container,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "999:999",
            "--env",
            "PGPASSWORD",
            "--env",
            "PGCONNECT_TIMEOUT=1",
            "--env",
            "HTTPS_PROXY=" + (proxy or ""),
            image,
            "psql",
            "-X",
            "-w",
            "-h",
            host,
            "-U",
            grant.user,
            "-d",
            grant.name,
            "-Atc",
            "SELECT 42",
        )
        # Trần gồm cả khởi động và dọn container; psql tự bỏ cuộc sau khoảng 2 giây.
        result, _, timed_out = capture(args, None, 20, env={"PGPASSWORD": grant.password})
        assert not timed_out, "sql_probe_timeout"
        return result.returncode == 0 and result.stdout.strip() == b"42"

    return probe


@pytest.fixture
def filesystem_scan(docker):
    def scan(container):
        result = docker.run("exec", container, "python", "-c", SCAN, timeout=18, check=False)
        assert result.returncode == 0, f"scan_exit_{result.returncode}"
        return json.loads(result.stdout)

    return scan


@pytest.fixture(autouse=True)
def worker_canaries(request, monkeypatch):
    marker = request.node.get_closest_marker("case")
    if marker is None or marker.args != ("secrets-not-in-sandbox",):
        return None
    root = request.getfixturevalue("session_root")
    values = tuple("canary-" + uuid4().hex for _ in range(6))
    home = root / "worker-home"
    home.mkdir()
    (home / "marker").write_text(values[1])
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("YUCREW_WORKER_CANARY", values[0])
    return values
