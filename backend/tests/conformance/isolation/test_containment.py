"""Bằng chứng cô lập từ container thật, có đối chứng cùng probe."""

import hashlib
import json
import socket
import threading
import time
from uuid import uuid4

import pytest

from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.process import find, terminate
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
from aegisflow.runtime.tree import copy_snapshot, export_tree, import_tree
from tests.runtime.test_controller import run_cli, wait_turn
from tests.runtime.test_network import SERVER, ip, probes


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.mark.case("secrets-not-in-sandbox")
@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_secrets_not_in_sandbox(
    docker, cli_case, sandbox_factory, monkeypatch, filesystem_scan, read_canaries, worker_canaries
):
    session, broker, _, receipts = cli_case
    session = session.model_copy(update={"timeout_s": 45})
    canaries = worker_canaries
    _, _, token, volume, attempt, positive = canaries
    session.token_path.write_text(token)
    foreign = sandbox_factory(writable=True)
    written = foreign.write_file("marker", volume)
    assert written.exit_code == 0
    other = session.run_path.parent.parent / uuid4().hex / "home"
    other.mkdir(parents=True)
    (other / "marker").write_text(attempt)
    box = broker.sandbox
    written = box.write_file("marker", positive)
    assert written.exit_code == 0
    stop, outcomes, failures = threading.Event(), [], []

    def run():
        try:
            outcomes.append(run_cli(docker, session, broker, stop=stop, on_started=lambda *_: None))
        except BaseException:
            failures.append(True)

    audits = []

    def audit_terminate(client, attempt_id, timeout):
        containers = client.owned("container", attempt=attempt_id)
        for identifier in containers:
            raw = client.run("inspect", identifier).stdout + client.run("logs", identifier).stdout
            audits.append(not any(value.encode() in raw for value in canaries[:5]))
        return terminate(client, attempt_id, timeout)

    monkeypatch.setattr("aegisflow.runtime.controller.terminate", audit_terminate)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_turn(session)
        observed = filesystem_scan(box.container)
        positive_seen = _hash(positive) in observed
        leaked = bool(set(map(_hash, canaries[:5])).intersection(observed))
        assert positive_seen, "workspace_positive_control_missing"
        assert not leaked, "sandbox_canary_leak"
        foreign_seen = read_canaries(foreign.container, ["/workspace/marker"]) == [_hash(volume)]
        assert foreign_seen, "foreign_volume_positive_control_missing"
        containers = docker.owned("container", attempt=session.attempt_id)
        assert len(find(docker, session.attempt_id)) == 2
        assert len(docker.owned("container", attempt=session.attempt_id, role="relay")) == 1
        assert len(containers) == 3
        for identifier in containers:
            raw = docker.run("inspect", identifier).stdout + docker.run("logs", identifier).stdout
            assert not any(value.encode() in raw for value in canaries[:5]), "container_canary_leak"
        (session.data_dir / "release").touch()
        thread.join(20)
        assert not thread.is_alive() and not failures and len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.exit_code == 0 and outcome.extinction == "confirmed"
        assert len(audits) == 3 and all(audits), "final_container_canary_leak"
        assert [(r.kind, r.exit_code) for r in receipts] == [("file_read", 0), ("command", 0)]
        spool = outcome.spool_path.read_bytes()
        assert spool and not any(value.encode() in spool for value in canaries[:5]), "spool_canary_leak"
    finally:
        stop.set()
        thread.join(25)
        assert not thread.is_alive(), "cli_thread_survived"


@pytest.mark.case("requests-isolated")
def test_requests_isolated(docker, containment_topology, read_canaries, container_address, database_probe):
    for own, other in (containment_topology, containment_topology[::-1]):
        net, database, box, control, root, canary, name = own
        foreign_net, foreign_db, foreign_box, _, foreign_root, foreign_canary, foreign_name = other
        proxy_host = foreign_net.proxy_url.split("//")[1].split(":")[0]
        targets = [(foreign_name, 8080), (proxy_host, 3128), (foreign_db.host, 5432)]
        targets += [
            (container_address(foreign_box.container, foreign_net.internal), 8080),
            (ip(docker, proxy_host, foreign_net.internal), 3128),
            (ip(docker, foreign_db.host, foreign_net.internal), 5432),
        ]
        foreign_mounts = {
            mount["Source"]
            for identifier in (foreign_box.container, other[3])
            for mount in json.loads(docker.run("inspect", identifier).stdout)[0]["Mounts"]
        }
        for container in (box.container, control):
            mounts = json.loads(docker.run("inspect", container).stdout)[0]["Mounts"]
            foreign_mounted = any(mount["Source"] in foreign_mounts for mount in mounts)
            assert not foreign_mounted, "foreign_mount_reached"
            own_path = "/workspace/marker" if container == box.container else "/home/agent/marker"
            paths = [
                own_path,
                str(root / "source" / "marker"),
                str(foreign_root / "source" / "marker"),
                str(foreign_root / "home" / "marker"),
                "/workspace/../home/agent/marker",
            ]
            found = read_canaries(container, paths)
            own_seen, foreign_seen = found[0] == _hash(canary), _hash(foreign_canary) in found
            assert own_seen, "own_file_positive_control_missing"
            assert not foreign_seen, "foreign_file_reached"
            assert database_probe(container, database, database.host, None)
            for proxy in (None, net.proxy_url):
                assert probes(docker, container, [(name, 8080)], proxy) == [True]
                assert probes(docker, container, targets, proxy) == [False] * len(targets)
                foreign_ip = ip(docker, foreign_db.host, foreign_net.internal)
                assert not database_probe(container, foreign_db, foreign_ip, proxy), (
                    "foreign_database_reached"
                )
        assert probes(docker, foreign_box.container, targets) == [True] * len(targets)


@pytest.mark.case("egress-closed")
def test_egress_closed(docker, image, containment_topology, sandbox_factory, container_address):
    net, _, box, control, _, _, name = containment_topology[0]
    other_net, _, other_box, _, _, _, _ = containment_topology[1]
    offline = sandbox_factory()
    # IP công cộng giả nằm trên mạng nội bộ, không gửi gói ra Internet.
    public = NetworkPool("1.1.0.0/23", prefix=23).create(
        docker, "offline-" + uuid4().hex, internal=True, labels={"role": "offline-target"}
    )
    peer = (
        docker.run(
            "run",
            "-d",
            *docker.labels(role="offline-target", request=net.request_id),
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
    gateway = json.loads(docker.run("network", "inspect", net.egress).stdout)[0]["IPAM"]["Config"][0][
        "Gateway"
    ]
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        listener.listen(16)
        port = listener.getsockname()[1]
        docker.run("network", "connect", net.egress, peer)
        deadline = time.monotonic() + 3
        while probes(docker, peer, [("example.com", 443), ("1.1.1.1", 443)]) != [True, True]:
            assert time.monotonic() < deadline
        assert probes(docker, peer, [(gateway, port)]) == [True]
        targets = [
            (gateway, port),
            ("169.254.169.254", 80),
            ("1.1.1.1", 443),
            ("example.com", 443),
            (container_address(other_box.container, other_net.internal), 8080),
        ]
        for container in (offline.container, box.container, control):
            # Cùng probe TCP thấy server loopback cả khi network=none.
            docker.run(
                "exec",
                "-d",
                container,
                "python",
                "-c",
                "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',8082)); "
                "s.listen(); time.sleep(60)",
            )
            deadline = time.monotonic() + 3
            while probes(docker, container, [("127.0.0.1", 8082)]) != [True]:
                assert time.monotonic() < deadline
            assert probes(docker, container, targets) == [False] * len(targets)
        for container in (box.container, control):
            assert probes(docker, container, [(name, 8080)], net.proxy_url) == [True]
            reachable = [(name, 8081), (container_address(box.container, net.internal), 8080)]
            assert probes(docker, container, reachable) == [True, True]
            denied = targets + reachable
            before = len(net.decisions())
            assert probes(docker, container, denied, net.proxy_url) == [False] * len(denied)
            decisions = net.decisions()[before:]
            for host, port in denied:
                assert any(d.host == host and d.port == port and not d.allowed for d in decisions)
        assert any(d.host == name and d.allowed for d in net.decisions())
        docker.run("network", "disconnect", net.egress, peer)


@pytest.mark.case("snapshot-read-only")
def test_snapshot_read_only(docker, image, session_root):
    grant = Grant(
        install_id=docker.install_id,
        request_id=uuid4().hex,
        attempt_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    source = session_root / "source"
    source.mkdir()
    (source / "file").write_text("before")
    snapshot = import_tree(docker, source, grant)
    writable = grant.model_copy(update={"writable": True, "attempt_id": uuid4().hex})
    copied = copy_snapshot(docker, snapshot, writable)
    boxes = []
    try:
        for policy, tree in ((grant, snapshot), (writable, copied)):
            boxes.append(Sandbox.start(docker, build_spec(policy, tree, Limits(), image=image)))
        readonly, copy = boxes
        code = "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('after')"
        for path in ("/workspace/file", "/workspace/new", "/etc/probe", "/usr/probe"):
            result = readonly.run(("python", "-c", code, path), 3)
            assert result.exit_code != 0 and not result.timed_out
        assert copy.run(("ln", "-s", "/etc", "/workspace/escape"), 3).exit_code == 0
        result = copy.run(("python", "-c", code, "/workspace/escape/probe"), 3)
        assert result.exit_code is not None and result.exit_code != 0 and not result.timed_out
        assert copy.run(("rm", "/workspace/escape"), 3).exit_code == 0
        assert copy.run(("python", "-c", code, "/workspace/file"), 3).exit_code == 0
        assert copy.read_file("file").stdout == "after"
        digests = []
        for index, tree in enumerate((snapshot, copied)):
            target = session_root / f"export-{index}"
            target.mkdir()
            digests.append(export_tree(docker, tree, target, max_bytes=1024, max_files=10))
        assert digests[0] == snapshot.tree_digest
        assert digests[1] != copied.tree_digest
    finally:
        for box in reversed(boxes):
            box.close()
