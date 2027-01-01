import json
import runpy
import shutil
import socket
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.docker import Docker, DockerError, capture
from aegisflow.runtime.network import HARDENING, Allow, NetworkError, NetworkPool, RequestNetwork

PROXY_PATH = Path(__file__).resolve().parents[3] / "deploy/runtime/egress_proxy.py"

SERVER = """
import socketserver,threading
class Handler(socketserver.BaseRequestHandler):
 def handle(self):
  self.request.recv(65536)
  self.request.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok')
class Server(socketserver.ThreadingTCPServer):
 allow_reuse_address=True
with Server(('0.0.0.0',8080),Handler) as server, Server(('0.0.0.0',8081),Handler) as other:
 threading.Thread(target=other.serve_forever,daemon=True).start()
 print('ready',flush=True)
 server.serve_forever()
"""
PROBE = """
import concurrent.futures,http.client,json,os,socket,sys
from urllib.parse import urlsplit
def probe(pair):
 host,port=pair
 try:
  if os.environ.get('HTTPS_PROXY'):
   proxy=urlsplit(os.environ['HTTPS_PROXY'])
   conn=http.client.HTTPConnection(proxy.hostname,proxy.port,timeout=.7)
   conn.set_tunnel(host,port)
   conn.connect()
   conn.close()
  else:
   socket.create_connection((host,port),.7).close()
  return True
 except OSError: return False
with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
 print(json.dumps(list(pool.map(probe,json.loads(sys.argv[1])))))
"""


def owned_name(docker, name):
    for identifier in docker.owned("container"):
        if docker.run("inspect", "--format", "{{.Name}}", identifier).stdout.strip() == ("/" + name).encode():
            return identifier
    raise AssertionError("Không tìm thấy container của test")


def ip(docker, name, network):
    info = json.loads(docker.run("inspect", owned_name(docker, name)).stdout)[0]
    return info["NetworkSettings"]["Networks"][network]["IPAddress"]


def extra(docker, image, net, name):
    args = ("run", "-d", "--name", name, *docker.labels(request=net.request_id, role="stub"))
    args += ("--network", net.internal, *HARDENING, "--user", "10001:10001")
    identifier = docker.run(*args, image, "python", "-u", "-c", SERVER).stdout.decode().strip()
    deadline = time.monotonic() + 5
    while b"ready\n" not in docker.run("logs", identifier).stdout:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return identifier


@pytest.fixture(scope="session", autouse=True)
def worktree_test_files(tmp_path_factory):
    """Dọn file giả do pytest tạo khi thư mục tạm nằm trong worktree."""
    root = tmp_path_factory.getbasetemp()
    try:
        yield
    finally:
        if root.is_relative_to(Path.cwd()):
            shutil.rmtree(root)


@pytest.fixture(scope="module")
def pair(docker, image):
    suffix = uuid4().hex
    names = ("stub-a-" + suffix, "stub-b-" + suffix)
    nets = []
    try:
        for name in names:
            entries = (Allow(host=name, port=8080, allow_private=True), Allow(host="private-stub", port=8080))
            nets.append(RequestNetwork(docker, uuid4().hex, entries, pool=NetworkPool()).start())
        a, b = nets
        dbs = (a.add_database(), b.add_database())
        boxes = tuple(extra(docker, image, net, name) for net, name in zip((a, b), names, strict=True))
        yield a, b, dbs, boxes, names
    finally:
        for net in reversed(nets):
            RequestNetwork.sweep(docker, net.request_id)


def probes(docker, box, targets, proxy=None):
    variables = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    args = tuple(part for key in variables for part in ("--env", key + "=" + proxy)) if proxy else ()
    return json.loads(docker.run("exec", *args, box, "python", "-c", PROBE, json.dumps(targets)).stdout)


@pytest.mark.parametrize("use_proxy", (False, True))
def test_two_requests_isolated_with_positive_controls(docker, image, pair, use_proxy):
    a, b, dbs, boxes, names = pair
    proxy_a = a.proxy_url if use_proxy else None
    proxy_b = b.proxy_url if use_proxy else None
    targets = [(dbs[1].host, 5432), (b.proxy_url.split("//")[1].split(":")[0], 3128), (names[1], 8080)]
    foreign = [
        pair for host, port in targets for pair in ((host, port), (ip(docker, host, b.internal), port))
    ]
    # Đối chứng TCP trong B cho mọi đích bị chặn từ A, kể cả proxy.
    assert all(probes(docker, boxes[1], foreign))
    assert probes(docker, boxes[0], [(names[0], 8080)], proxy_a) == [True]
    assert probes(docker, boxes[1], [(names[1], 8080)], proxy_b) == [True]
    assert probes(docker, boxes[0], foreign, proxy_a) == [False] * len(foreign)
    # PostgreSQL thật: xác thực và thực thi SQL từ namespace của A.
    grant = dbs[0]
    args = ("docker", "run", "--pull", "never", "--rm", *docker.labels(request=a.request_id, role="probe"))
    args += ("--network", a.internal, "--env", "PGPASSWORD", "--env", "PGCONNECT_TIMEOUT=2")
    args += ("--env", "HTTPS_PROXY=" + a.proxy_url) if use_proxy else ()
    args += ("postgres:17", "psql", "-X", "-w", "-h", grant.host, "-U", grant.user)
    result, _, timed_out = capture(
        (*args, "-d", grant.name, "-Atc", "SELECT 42"), None, 8, env={"PGPASSWORD": grant.password}
    )
    assert not timed_out and result.returncode == 0
    assert result.stdout.strip() == b"42"


def test_host_and_offline_global_route_blocked_with_positive_controls(docker, image, pair):
    a, _, _, boxes, _ = pair
    # Đích "Internet" là IP global giả đặt ngay trong mạng test, không gọi mạng ngoài.
    public = NetworkPool("11.213.250.0/27").create(
        docker, "control-" + uuid4().hex, internal=False, labels={"request": a.request_id}
    )
    args = ("run", "-d", *docker.labels(request=a.request_id, role="probe"), "--network", public)
    control = docker.run(*args, image, "python", "-u", "-c", SERVER).stdout.decode().strip()
    deadline = time.monotonic() + 5
    while b"ready\n" not in docker.run("logs", control).stdout:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    gateway = json.loads(docker.run("network", "inspect", public).stdout)[0]["IPAM"]["Config"][0]["Gateway"]
    address = json.loads(docker.run("inspect", control).stdout)[0]["NetworkSettings"]["Networks"]
    target = next(iter(address.values()))["IPAddress"]
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        port = listener.getsockname()[1]
        destinations = [(gateway, port), (target, 8080)]
        assert probes(docker, control, destinations) == [True, True]
        for proxy in (None, a.proxy_url):
            assert probes(docker, boxes[0], destinations, proxy) == [False, False]


def test_proxy_policy_and_decisions_without_headers(docker, pair):
    a, _, _, boxes, names = pair
    docker.run("network", "connect", "--alias", "private-stub", a.internal, boxes[1])
    proxy = a.proxy_url.split("//")[1].split(":")[0]
    assert probes(docker, boxes[0], [(names[0], 8081), ("private-stub", 8080)]) == [True, True]
    canary = "header-" + uuid4().hex
    requests = (
        f"CONNECT {names[0]}:8080 HTTP/1.1\r\nX-Test: {canary}\r\n\r\n",
        f"CONNECT {names[1]}:8080 HTTP/1.1\r\n\r\n",
        f"CONNECT {names[0]}:8081 HTTP/1.1\r\n\r\n",
        "CONNECT private-stub:8080 HTTP/1.1\r\n\r\n",
        f"CONNECT {ip(docker, names[0], a.internal)}:8080 HTTP/1.1\r\n\r\n",
        f"GET http://{names[0]}:8080/ HTTP/1.1\r\n\r\n",
        f"CONNECT {names[0]}:8080 HTTP/1.1\r\nX: " + "a" * 33000 + "\r\n\r\n",
    )
    code = """
import json,socket,sys
results=[]
for request in json.loads(sys.argv[2]):
 with socket.create_connection((sys.argv[1],3128),2) as conn:
  conn.sendall(request.encode())
  status=conn.recv(4096).split(b'\\r\\n')[0]
  if b'200' in status:
   conn.sendall(b'GET / HTTP/1.1\\r\\n\\r\\n')
   assert b'ok' in conn.recv(4096)
  results.append(b'200' in status)
print(json.dumps(results))
"""
    try:
        result = docker.run("exec", boxes[0], "python", "-c", code, proxy, json.dumps(requests))
        assert json.loads(result.stdout) == [True, False, False, False, False, False, False]
        decisions = a.decisions()
        assert any(d.host == names[0] and d.port == 8080 and d.allowed for d in decisions)
        assert any(d.host == "private-stub" and not d.allowed for d in decisions)
        assert sum(not d.allowed for d in decisions) >= 6
        assert canary not in "".join(d.model_dump_json() for d in decisions)
        assert canary.encode() not in docker.run("logs", owned_name(docker, proxy)).stdout
    finally:
        docker.run("network", "disconnect", a.internal, boxes[1])


def test_pool_skips_taken_and_exhausts_without_leftovers(docker, monkeypatch):
    request = uuid4().hex
    pool = NetworkPool("10.214.250.0/27", prefix=28)
    labels = {"request": request}
    original = docker.run
    blocked = []
    attempts = []

    def take_first_subnet(*args, **kwargs):
        if args[:2] == ("network", "create"):
            attempts.append(args[args.index("--subnet") + 1])
            if not blocked:
                original(*args[:-1], "blocker-" + request)
                blocked.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", take_first_subnet)
    try:
        second = pool.create(docker, "pool-b-" + request, internal=True, labels=labels)
        assert len(attempts) == 2 and attempts[0] != attempts[1]
        with pytest.raises(NetworkError, match="^network_pool_exhausted$"):
            pool.create(docker, "pool-c-" + request, internal=True, labels=labels)
        identifiers = docker.owned("network", request=request)
        assert len(identifiers) == 2 and any(second.startswith(item) for item in identifiers)
        assert len(attempts) == 4
        with pytest.raises(DockerError, match="docker_failed"):
            NetworkPool("10.214.251.0/27").create(
                docker,
                "pool-b-" + request,
                internal=True,
                labels=labels,
            )
        assert len(attempts) == 5
    finally:
        RequestNetwork.sweep(docker, request)
    assert not docker.owned("network", request=request)


def test_close_retry_removed_database_and_sweep_preserve_other_request(docker, pair, monkeypatch):
    other = pair[1]
    surviving = docker.owned("container", request=other.request_id)
    net = RequestNetwork(docker, uuid4().hex, (), pool=NetworkPool()).start()
    assert net.proxy_url is None
    assert len(docker.owned("network", request=net.request_id)) == 1
    grant = net.add_database()
    identifier = docker.owned("container", request=net.request_id, role="database")[0]
    info = json.loads(docker.run("inspect", identifier).stdout)[0]
    password_hidden = grant.password not in json.dumps((info["Path"], info["Args"]))
    assert password_hidden
    with pytest.raises(DockerError) as error:
        docker.run("exec", identifier, "sh", "-c", 'printf "%s" "$POSTGRES_PASSWORD" >&2; exit 1')
    error_hidden = grant.password not in str(error.value)
    assert error_hidden
    docker.run("rm", "-f", identifier)
    original = docker.run
    reached = []

    def fail_once(*args, **kwargs):
        if args[:2] == ("network", "rm") and not reached:
            reached.append(True)
            raise DockerError("docker_unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", fail_once)
    net.close()
    assert docker.owned("container", request=net.request_id) == ()
    assert docker.owned("network", request=net.request_id) == ()
    assert reached
    net.close()
    net.close()
    assert not docker.owned("network", request=net.request_id)
    dropped = RequestNetwork(
        docker, uuid4().hex, (Allow(host="stub", port=8080),), pool=NetworkPool()
    ).start()
    request_id = dropped.request_id
    del dropped
    RequestNetwork.sweep(docker, request_id)
    assert not docker.owned("container", request=request_id)
    assert not docker.owned("network", request=request_id)
    assert docker.owned("container", request=other.request_id) == surviving


@pytest.mark.parametrize("answer", ("public", "mixed", "empty", "literal"))
def test_proxy_checks_all_dns_answers_and_connects_without_second_lookup(monkeypatch, capsys, answer):
    from types import SimpleNamespace

    namespace = runpy.run_path(str(PROXY_PATH))
    calls, connections = [], []
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("11.213.250.2", 8080))]
    if answer == "mixed":
        addresses.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8080)))
    if answer == "empty":
        addresses = []
    host = "127.0.0.1" if answer == "literal" else "stub"

    def resolve(*args, **kwargs):
        calls.append(args)
        return addresses

    class Upstream:
        def settimeout(self, value):
            pass

        def connect(self, address):
            connections.append(address)

        def close(self):
            pass

    client, connection = socket.socketpair()
    with client, connection, monkeypatch.context() as patch:
        client.sendall(f"CONNECT {host}:8080 HTTP/1.1\r\n\r\n".encode())
        patch.setattr(socket, "getaddrinfo", resolve)
        patch.setattr(socket, "socket", lambda *args: Upstream())
        patch.setattr(namespace["select"], "select", lambda *args: ((), (), ()))
        server = SimpleNamespace(allowed={(host, 8080): answer in {"empty", "literal"}})
        namespace["Proxy"](connection, None, server)
        assert (b"200" in client.recv(4096)) == (answer == "public")
    assert connections == ([("11.213.250.2", 8080)] if answer == "public" else [])
    assert len(calls) == (0 if answer == "literal" else 1)
    assert json.loads(capsys.readouterr().out)["allowed"] == (answer == "public")


def test_start_failure_after_creation_is_swept(docker, monkeypatch):
    net = RequestNetwork(docker, uuid4().hex, (Allow(host="stub", port=8080),), pool=NetworkPool())
    original = docker.run
    reached = []

    def fail_after_create(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[:2] == ("run", "-d") or args[0] == "create":
            reached.append(True)
            raise DockerError("docker_unavailable")
        return result

    monkeypatch.setattr(docker, "run", fail_after_create)
    with pytest.raises(DockerError, match="docker_unavailable"):
        net.start()
    assert reached
    assert not docker.owned("container", request=net.request_id)
    assert not docker.owned("network", request=net.request_id)


def test_proxy_connection_limit_and_idle_timeout():

    namespace = runpy.run_path(str(PROXY_PATH))
    clients = []
    with namespace["Server"](("127.0.0.1", 0), []) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for _ in range(65):
                clients.append(socket.create_connection(server.server_address, 1))
            clients[-1].settimeout(1)
            assert clients[-1].recv(1) == b""
            for client in clients[:-1]:
                client.settimeout(0.001)
                with pytest.raises(TimeoutError):
                    client.recv(1)
            clients[0].settimeout(namespace["HEADER_TIMEOUT"] + 1)
            assert b"403" in clients[0].recv(4096)
        finally:
            for client in clients:
                client.close()
            server.shutdown()
            thread.join(2)
            assert not thread.is_alive()


def test_tunnel_survives_silence_longer_than_the_header_timeout(monkeypatch):
    # Máy có `::1 localhost` trả IPv6 trước, còn upstream ở đây chỉ nghe IPv4.
    resolve = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, family=0, *a, **k: resolve(host, port, socket.AF_INET, *a, **k),
    )
    namespace = runpy.run_path(str(PROXY_PATH))
    pause = namespace["HEADER_TIMEOUT"] + 1
    with socket.create_server(("127.0.0.1", 0)) as upstream:
        port = upstream.getsockname()[1]

        def slow():
            conn, _ = upstream.accept()
            with conn:
                conn.recv(16)
                time.sleep(pause)
                conn.sendall(b"late")

        worker = threading.Thread(target=slow, daemon=True)
        worker.start()
        entries = [{"host": "localhost", "port": port, "allow_private": True}]
        with namespace["Server"](("127.0.0.1", 0), entries) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with socket.create_connection(server.server_address, pause + 3) as client:
                    client.sendall(f"CONNECT localhost:{port} HTTP/1.1\r\n\r\n".encode())
                    assert b"200" in client.recv(4096)
                    client.sendall(b"ask")
                    assert client.recv(16) == b"late"
            finally:
                server.shutdown()


def test_close_keeps_other_containers_of_the_same_request(docker, image):
    request = uuid4().hex
    first, second = (RequestNetwork(docker, request, (), pool=NetworkPool()).start() for _ in range(2))
    try:
        preview = extra(docker, image, second, "preview-" + uuid4().hex)
        first.close()
        assert docker.owned("container", request=request) == (preview,)
        assert len(docker.owned("network", request=request)) == 1
    finally:
        RequestNetwork.sweep(docker, request)


def test_provider_relay_internal_only_and_cleanup(docker, image, tmp_path):
    import os

    from aegisflow.runtime.network import ProviderRelay
    from aegisflow.runtime.provider_egress import Origin, Trust
    from tests.runtime.test_provider_egress import certificate_files

    ca, private = certificate_files(tmp_path)
    key, token = "key-" + uuid4().hex, uuid4().hex
    key_file = tmp_path / "provider-key"
    key_file.write_text(key)
    key_file.chmod(0o600)
    origin = Origin("https://provider.test:8443/api")
    net = RequestNetwork(
        docker,
        uuid4().hex,
        (Allow(host=origin.host, port=origin.port),),
        pool=NetworkPool("11.215.0.0/16"),
        relay=ProviderRelay(
            origin="https://provider.test:8443/api",
            key_file=key_file,
            token=token,
            style="bearer",
            paths=(("POST", "/api/check"),),
        ),
        trust=Trust((), str(ca)),
    )
    server = """
import ssl,socket
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain('/cert/ca.pem','/cert/tls-key.pem')
with socket.create_server(('0.0.0.0',8443)) as listener:
 print('ready',flush=True)
 while True:
  conn,_=listener.accept()
  try:
   with ctx.wrap_socket(conn,server_side=True) as stream:
    file=stream.makefile('rb')
    file.readline()
    length=0
    authorized=False
    expected=b'Bearer '+open('/cert/provider-key','rb').read().strip()
    while True:
     line=file.readline()
     if line==b'\\r\\n': break
     if line.lower().startswith(b'content-length:'): length=int(line.split(b':')[1])
     if line.lower().startswith(b'authorization:'): authorized=line.split(b':',1)[1].strip()==expected
    file.read(length)
    if not authorized: raise OSError()
    stream.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok')
  except OSError: pass
"""
    try:
        net.start()
        assert net.proxy_url is None
        assert not docker.owned("container", network=net._stem, role="proxy")
        target = (
            docker.run(
                "run",
                "-d",
                *docker.labels(request=net.request_id, role="stub"),
                "--network",
                net.egress,
                "--network-alias",
                origin.host,
                *HARDENING,
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--mount",
                f"type=bind,src={tmp_path},dst=/cert,readonly",
                image,
                "python",
                "-u",
                "-c",
                server,
            )
            .stdout.decode()
            .strip()
        )
        deadline = time.monotonic() + 5
        while b"ready" not in docker.run("logs", target).stdout:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        probe = extra(docker, image, net, "relay-probe-" + uuid4().hex)
        code = """
import http.client,json,socket,sys
from urllib.parse import urlsplit
url=urlsplit(sys.argv[1])
c=http.client.HTTPConnection(url.hostname,url.port,timeout=3)
c.request('POST','/api/check',b'{}',{'Authorization':'Bearer '+sys.argv[2]})
r=c.getresponse()
print(json.dumps([r.status,r.read().decode()]))
"""
        response = docker.run("exec", probe, "python", "-c", code, net.relay_url, token)
        identifier = docker.owned("container", network=net._stem, role="relay")[0]
        assert json.loads(response.stdout) == [200, "ok"], docker.run("logs", identifier).stdout
        direct_ip = json.loads(docker.run("inspect", target).stdout)[0]["NetworkSettings"]["Networks"][
            net.egress
        ]["IPAddress"]
        assert probes(docker, probe, [(direct_ip, 8443)]) == [False]
        identifier = docker.owned("container", network=net._stem, role="relay")[0]
        inspection = json.loads(docker.run("inspect", identifier).stdout)[0]
        hidden = key not in json.dumps(inspection)
        assert hidden
        mounts = inspection["Mounts"]
        assert any(m["Destination"] == "/run/provider-key" and not m["RW"] for m in mounts)
        assert inspection["HostConfig"]["ReadonlyRootfs"]
        assert inspection["HostConfig"]["CapDrop"] == ["ALL"]
        hidden = key not in docker.run("logs", identifier).stdout.decode()
        assert hidden
        docker.run("rm", "-f", probe)
        docker.run("rm", "-f", target)
        net.close()
        assert not docker.owned("container", network=net._stem)
        assert not docker.owned("network", network=net._stem)
        assert net.relay_url is None
    finally:
        RequestNetwork.sweep(docker, net.request_id)


def test_remove_retries_a_transient_docker_error(docker, image, monkeypatch):
    net = RequestNetwork(
        docker, uuid4().hex, (Allow(host="example.com", port=443),), pool=NetworkPool()
    ).start()
    original = docker.run
    failed = []

    def once(*args, **kwargs):
        if args[:2] == ("rm", "-f") and not failed:
            failed.append(True)
            raise DockerError("docker_timeout")
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", once)
    net.close()
    assert docker.owned("container", network=net._stem) == ()
    assert docker.owned("network", network=net._stem) == ()


def test_remove_reports_what_it_could_not_remove():
    from types import SimpleNamespace
    from typing import cast

    def refuse(*args):
        raise DockerError("docker_timeout")

    stuck = SimpleNamespace(owned=lambda kind, **labels: ("left",), run=refuse)
    with pytest.raises(DockerError) as error:
        RequestNetwork._remove(cast(Docker, stuck), role="relay")
    assert error.value.code == "docker_timeout"
