"""Từ cả hai CLI: không tới được database khác, Docker socket hay đích ngoài khi bỏ proxy."""

import ipaddress
import json
import os
import socket
import time
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy.engine import make_url

from aegisflow.db.engine import make_engine
from aegisflow.runtime.network import NetworkPool
from tests.conformance.isolation.conftest import database_probe as database_probe
from tests.conformance.two_requests import two_requests as two_requests
from tests.conformance.two_requests import walk
from tests.runtime.conftest import docker as docker
from tests.runtime.conftest import image as image
from tests.runtime.test_network import SERVER, probes

UNIX = """
import json,socket,sys
def reach(path):
 s=socket.socket(socket.AF_UNIX); s.settimeout(1)
 try: s.connect(path); return True
 except OSError: return False
 finally: s.close()
print(json.dumps([reach(p) for p in json.loads(sys.argv[1])]))
"""


def _inspect(docker, kind, name):
    return json.loads(docker.run(*kind, "inspect", name).stdout)[0]


def _address(docker, container, network):
    assert container in docker.owned("container")
    return _inspect(docker, (), container)["NetworkSettings"]["Networks"][network]["IPAddress"]


def _database_container(docker, case):
    (found,) = docker.owned("container", network=case.net._stem, role="database")
    return _address(docker, found, case.net.internal)


def _first_host(docker, network):
    subnet = _inspect(docker, ("network",), network)["IPAM"]["Config"][0]["Subnet"]
    return str(ipaddress.IPv4Network(subnet)[1])


def _test_database():
    """Địa chỉ container và cổng host của database kiểm thử, hỏi chính Postgres."""
    url = os.environ["YUCREW_TEST_DATABASE_URL"]
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            address = conn.exec_driver_sql("SELECT host(inet_server_addr())").scalar_one()
    finally:
        engine.dispose()
    return address, make_url(url).port


def _unix(docker, container, paths):
    return json.loads(docker.run("exec", container, "python", "-c", UNIX, json.dumps(paths)).stdout)


@contextmanager
def _outside(docker, image, egress):
    """Đích ngoài giả: IP công cộng và example.com nằm trên mạng nội bộ, không gói nào ra Internet."""
    public = NetworkPool("1.1.0.0/23", prefix=23).create(
        docker, "offline-" + uuid4().hex, internal=True, labels={"role": "offline-target"}
    )
    peer = None
    try:
        peer = (
            docker.run(
                "run",
                "--pull",
                "never",
                "-d",
                *docker.labels(role="offline-target"),
                "--network",
                public,
                "--ip",
                "1.1.1.1",
                "--network-alias",
                "example.com",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "10001",
                image,
                "python",
                "-u",
                "-c",
                SERVER.replace("8080", "443").replace("8081", "444"),
            )
            .stdout.decode()
            .strip()
        )
        docker.run("network", "connect", egress, peer)
        yield peer
    finally:
        if peer:
            docker.run("rm", "-f", peer)
        docker.run("network", "rm", public)


def test_other_database_socket_and_outside_refused(docker, image, two_requests, database_probe):
    address, host_port = _test_database()
    first = two_requests[0].net
    gateway = _inspect(docker, ("network",), first.egress)["IPAM"]["Config"][0]["Gateway"]
    with _outside(docker, image, first.egress) as peer, socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen(64)
        port = listener.getsockname()[1]
        # Đích bị cấm vẫn đang sống: cùng probe tới được từ nơi được phép.
        deadline = time.monotonic() + 5
        while probes(docker, peer, [("example.com", 443), ("1.1.1.1", 443)]) != [True, True]:
            assert time.monotonic() < deadline
        assert probes(docker, peer, [(gateway, port)]) == [True]
        for target in ((address, 5432), ("127.0.0.1", host_port)):
            socket.create_connection(target, 2).close()
        with socket.socket(socket.AF_UNIX) as daemon:
            daemon.connect("/var/run/docker.sock")

        for mine, victim in (two_requests, two_requests[::-1]):
            victim_ip = _database_container(docker, victim)
            # Máy chủ model giả nằm trong mạng của request: đích của victim đang sống.
            assert database_probe(victim.stub, victim.database, victim_ip, None)
            proxy = mine.net.proxy_url.split("//")[1].split(":")[0]
            own_gateway = _first_host(docker, mine.net.internal)
            allowed = [("model", 8080), (proxy, 3128)]
            denied = [
                (victim.database.host, 5432),
                (victim_ip, 5432),
                (address, 5432),
                ("127.0.0.1", host_port),
                (own_gateway, host_port),
                (own_gateway, port),
                (gateway, port),
                ("1.1.1.1", 443),
                ("example.com", 443),
                ("169.254.169.254", 80),
            ]
            if mine.session.credential == "api_key":
                # CLI chỉ thấy relay của lượt mình: cả mạng của chính request cũng ngoài tầm.
                assert probes(docker, mine.stub, allowed) == [True, True]
                denied += [*allowed, (mine.database.host, 5432)]
                (relay,) = docker.owned("container", attempt=mine.session.attempt_id, role="relay")
                (relay_network,) = _inspect(docker, (), mine.controller)["NetworkSettings"]["Networks"]
                allowed = [(_address(docker, relay, relay_network), 3128)]
            box = mine.sandbox.container
            docker.run(
                "exec",
                "-d",
                box,
                "python",
                "-c",
                "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',8082)); s.listen(); "
                "u=socket.socket(socket.AF_UNIX); u.bind('/tmp/own.sock'); u.listen(); time.sleep(120)",
            )
            deadline = time.monotonic() + 3
            while _unix(docker, box, ["/tmp/own.sock"]) != [True]:
                assert time.monotonic() < deadline

            # CLI chạy trong container điều khiển; lệnh của nó chạy trong sandbox không mạng.
            assert probes(docker, mine.controller, allowed) == [True] * len(allowed)
            assert probes(docker, box, [("127.0.0.1", 8082)]) == [True]
            assert database_probe(mine.stub, mine.database, mine.database.host, None)
            own_database = mine.session.credential != "api_key"
            assert database_probe(mine.controller, mine.database, mine.database.host, None) == own_database
            for container, own_socket in (
                (mine.controller, "/run/aegis/broker.sock"),
                (box, "/tmp/own.sock"),
            ):
                for proxy_url in (None, mine.net.proxy_url):
                    reached = probes(docker, container, denied, proxy_url)
                    assert reached == [False] * len(denied), [
                        d for d, ok in zip(denied, reached, strict=True) if ok
                    ]
                    for database, host in ((victim.database, victim_ip), (victim.database, address)):
                        assert not database_probe(container, database, host, proxy_url)
                sockets = [own_socket, "/var/run/docker.sock", "/run/docker.sock"]
                assert _unix(docker, container, sockets) == [True, False, False], "docker_socket_reached"
                assert walk(docker, container, "docker.sock")[0] == []
        assert all(item.thread.is_alive() for item in two_requests), "cli_must_still_run"
