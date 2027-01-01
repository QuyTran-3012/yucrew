"""S2: quyền thực tế của mọi hộp đang chạy trong một stage thật."""

import fcntl
import ipaddress
import json
import runpy
import shutil
import socket
import socketserver
import struct
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
from aegisflow.runtime.tree import import_tree
from tests.conformance.worker_stage import *  # noqa: F403
from tests.conformance.worker_stage import wait_for

PROBE = Path(__file__).with_name("worker-isolation-probe.py").read_text()


@pytest.fixture
def session_root():
    # Đường dẫn ngắn cho Unix socket; host và worker vẫn gắn cùng đường dẫn.
    root = Path(tempfile.mkdtemp(prefix="af-s2-", dir="/tmp"))
    root.chmod(0o700)
    try:
        yield root
    finally:
        shutil.rmtree(root)


@pytest.fixture
def worker_network_policy():
    return True


class Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 128


class Listener6(Listener):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"isolation-control\n")


def test_listener_accepts_probe_burst():
    with ExitStack() as stack:
        server = stack.enter_context(Listener(("127.0.0.1", 0), Handler))
        connected = 0
        for _ in range(16):
            try:
                stack.enter_context(
                    socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=0.25)
                )
            except OSError:
                break
            connected += 1
        assert connected == 16, "listener_backlog_too_small"


def listen(stack, address, port=0):
    server_type = Listener6 if ":" in address else Listener
    server = stack.enter_context(server_type((address, port), Handler))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    stack.callback(thread.join, 2)
    stack.callback(server.shutdown)
    return server.server_address[1]


def lan_addresses():
    addresses = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        for _, name in socket.if_nameindex():
            if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr")):
                continue
            try:
                raw = fcntl.ioctl(client.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
            except OSError:
                continue
            addresses.append(socket.inet_ntoa(raw[20:24]))
    ipv6 = Path("/proc/net/if_inet6")
    if ipv6.exists():
        for row in ipv6.read_text().splitlines():
            value, _, _, scope, flags, name = row.split()
            if name == "lo" or name.startswith(("docker", "veth", "br-", "virbr")):
                continue
            if int(flags, 16) & 0x40:
                continue
            address = str(ipaddress.IPv6Address(int(value, 16)))
            addresses.append(address + ("%" + name if int(scope, 16) == 0x20 else ""))
    return tuple(dict.fromkeys(addresses))


def test_lan_inventory_includes_ipv6(monkeypatch):
    monkeypatch.setattr(socket, "if_nameindex", lambda: ((1, "lo"), (2, "eth-test")))
    monkeypatch.setattr(fcntl, "ioctl", lambda *args: bytes(20) + socket.inet_aton("192.0.2.9"))
    read_text, exists = Path.read_text, Path.exists
    rows = (
        "20010db8000000000000000000000009 02 40 00 80 eth-test\n"
        "fe800000000000000000000000000009 02 40 20 80 eth-test\n"
        "20010db800000000000000000000000a 03 40 00 40 eth-test\n"
        "20010db800000000000000000000000b 04 40 00 80 br-test\n"
    )
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda p, *a, **kw: rows if str(p) == "/proc/net/if_inet6" else read_text(p, *a, **kw),
    )
    monkeypatch.setattr(Path, "exists", lambda p: str(p) == "/proc/net/if_inet6" or exists(p))
    assert lan_addresses() == ("192.0.2.9", "2001:db8::9", "fe80::9%eth-test"), "host_ipv6_inventory_missing"


def inspect(docker, identifier):
    assert identifier in docker.owned("container"), "container_not_owned"
    return json.loads(docker.run("inspect", identifier).stdout)[0]


def test_weakening_keeps_stage_lan_snapshot(monkeypatch, tmp_path):
    lan = ("192.0.2.9", "2001:db8::9", "fe80::9%eth-test")
    seen = []

    def changed_inventory():
        raise AssertionError("lan_inventory_read_again")

    def network(*args, lan, **kwargs):
        seen.append(lan)

    monkeypatch.setattr(__name__ + ".lan_addresses", changed_inventory)
    monkeypatch.setattr(__name__ + ".network_weakenings", network)
    assert weakening_checks(None, {}, {}, tmp_path, {}, 1, None, None, [], lan=lan) == []
    assert seen == [lan]


def probe(docker, identifier, config, *, user=None):
    options = () if user is None else ("--user", user)
    executable = ("python",)
    if any(m["Destination"] == "/opt/isolation-python" for m in inspect(docker, identifier)["Mounts"]):
        options += (
            "--env",
            "PYTHONHOME=/opt/isolation-python",
            "--env",
            "LD_LIBRARY_PATH=/opt/isolation-python/lib",
        )
        executable = ("/opt/isolation-python/bin/python3",)
    result = docker.run(
        "exec", *options, identifier, *executable, "-c", PROBE, json.dumps(config), timeout=90, check=False
    )
    assert result.returncode == 0, "isolation_probe_failed"
    return json.loads(result.stdout)


def expect(result, section, code, expected):
    assert result[section][code] == expected, f"{section}:{code}"


@contextmanager
def weakened_box(docker, info, *, change=None, extra=(), command=None):
    """Phát lại cấu hình thật; mỗi đối chứng chỉ đổi một lớp được nêu tên."""
    host, config = info["HostConfig"], info["Config"]
    options = {
        "read-only": ("--read-only",) if host["ReadonlyRootfs"] else (),
        "cap-drop": tuple(part for cap in host["CapDrop"] or () for part in ("--cap-drop", cap)),
        "security-opt": tuple(part for opt in host["SecurityOpt"] or () for part in ("--security-opt", opt)),
        "user": ("--user", config["User"]),
        "network": ("--network", host["NetworkMode"]),
        "pids": ("--pids-limit", str(host["PidsLimit"])),
        "memory": ("--memory", str(host["Memory"]), "--memory-swap", str(host["MemorySwap"])),
    }
    if change:
        key, value = change
        if not key.startswith("mount:"):
            options[key] = value
    args = ["create", *docker.labels(role="weakening")]
    for value in options.values():
        args.extend(value)
    for destination, value in (host.get("Tmpfs") or {}).items():
        args.extend(("--tmpfs", f"{destination}:{value}"))
    for mount in info["Mounts"]:
        if mount["Type"] == "tmpfs":
            continue
        source = mount["Name"] if mount["Type"] == "volume" else mount["Source"]
        value = f"type={mount['Type']},src={source},dst={mount['Destination']}"
        writable = mount["RW"] or (change and change[0] == "mount:" + mount["Destination"])
        args.extend(("--mount", value + ("" if writable else ",readonly")))
    for value in config["Env"] or ():
        args.extend(("--env", value))
    for group in host["GroupAdd"] or ():
        args.extend(("--group-add", group))
    for limit in host["Ulimits"] or ():
        args.extend(("--ulimit", f"{limit['Name']}={limit['Soft']}:{limit['Hard']}"))
    if host["NanoCpus"]:
        args.extend(("--cpus", str(host["NanoCpus"] / 10**9)))
    executable = "python"
    if any(m["Destination"] == "/opt/isolation-python" for m in info["Mounts"]):
        executable = "/opt/isolation-python/bin/python3"
        args.extend(
            (
                "--env",
                "PYTHONHOME=/opt/isolation-python",
                "--env",
                "LD_LIBRARY_PATH=/opt/isolation-python/lib",
            )
        )
    args.extend((*extra, "--entrypoint", executable, info["Image"]))
    args.extend(command or ("-c", "import time; time.sleep(1800)"))
    identifier = docker.run(*args).stdout.decode().strip()
    try:
        if not change or change[0] != "network":
            for network in info["NetworkSettings"]["Networks"]:
                if network != host["NetworkMode"]:
                    docker.run("network", "connect", network, identifier)
        docker.run("start", identifier)
        yield identifier
    finally:
        assert identifier in docker.owned("container"), "weakening_not_owned"
        docker.run("rm", "-f", "-v", identifier, timeout=60)


def weakening_checks(
    docker,
    infos,
    files,
    data,
    ports,
    control_port,
    foreign_network,
    foreign_address,
    red,
    *,
    lan,
    selected=None,
):

    def rejects(name, result, section, code, expected):
        with pytest.raises(AssertionError, match=f"^{section}:{code}(?:\n|$)"):
            expect(result, section, code, expected)
        red.append(name)
        print("weakening-red=" + name, flush=True)

    marker = data / "weakening-marker"
    marker.write_text("control-" + uuid4().hex)
    marker.chmod(0o644)
    for role, info in infos.items():
        if selected is not None and role not in selected:
            continue
        with weakened_box(docker, info) as baseline:
            normal = probe(docker, baseline, {"resources": True})
            for code in normal["privileges"]:
                expect(normal, "privileges", code, True)
            for code in ("pids-over-limit-denied", "memory-over-limit-denied"):
                expect(normal, "resources", code, True)
            root = probe(docker, baseline, {}, user="0")
            for code in ("raw-socket-denied", "device-denied"):
                expect(root, "privileges", code, True)
            # Cùng UID ở hộp khác: chỉ PID namespace được thay ở đối chứng sau.
            peer_pid = inspect(docker, baseline)["State"]["Pid"]
            if role not in {"worker", "preview-service"}:
                path = f"/proc/{peer_pid}/environ"
                expect(probe(docker, info["Id"], {"files": {"peer": path}}), "files", "peer", False)
                with weakened_box(docker, info, extra=("--pid", "host")) as box:
                    rejects(
                        f"{role}:pid-namespace",
                        probe(docker, box, {"files": {"peer": path}}),
                        "files",
                        "peer",
                        False,
                    )
        controls = (
            ("read-only", ("read-only", ()), "root-write-denied", None),
            ("cap-drop", ("cap-drop", ()), "raw-socket-denied", "0"),
            ("no-new-privileges", ("security-opt", ()), "no-new-privileges", None),
            ("non-root", ("user", ("--user", "0")), "non-root", None),
        )
        for name, change, code, user in controls:
            with weakened_box(docker, info, change=change) as box:
                result = probe(docker, box, {}, user=user)
                rejects(f"{role}:{name}", result, "privileges", code, True)
                if name == "cap-drop":
                    rejects(
                        f"{role}:device",
                        result,
                        "privileges",
                        "device-denied",
                        True,
                    )
                if name == "non-root":
                    rejects(f"{role}:setuid", result, "privileges", "setuid-denied", True)
        limits = {"pids": info["HostConfig"]["PidsLimit"], "memory": info["HostConfig"]["Memory"]}
        for name, change, code in (
            ("pids", ("pids", ("--pids-limit", str(limits["pids"] + 32))), "pids-over-limit-denied"),
            (
                "memory",
                (
                    "memory",
                    (
                        "--memory",
                        str(limits["memory"] + 128 * 1024**2),
                        "--memory-swap",
                        str(limits["memory"] + 128 * 1024**2),
                    ),
                ),
                "memory-over-limit-denied",
            ),
        ):
            with weakened_box(docker, info, change=change) as box:
                result = probe(docker, box, {"resources": True, "resource_limits": limits})
                rejects(f"{role}:{name}", result, "resources", code, True)
        canary = "inspect-control-" + uuid4().hex
        with weakened_box(docker, info, extra=("--env", f"ISOLATION_CANARY={canary}")) as box:
            clean = canary.encode() not in docker.run("inspect", box).stdout
            rejects(
                f"{role}:inspect-secret",
                {"inspect": {"secret-values-absent": clean}},
                "inspect",
                "secret-values-absent",
                True,
            )
        if role in {"worker", "preview-service"}:
            extra = ("--mount", f"type=bind,src={marker},dst=/run/isolation-extra,readonly")
            with weakened_box(docker, info, extra=extra) as box:
                expected = {m["Destination"] for m in info["Mounts"]}
                matched = {m["Destination"] for m in inspect(docker, box)["Mounts"]} == expected
                rejects(
                    f"{role}:mount-allowlist", {"mounts": {"allowlist": matched}}, "mounts", "allowlist", True
                )
            for index, mount in enumerate(info["Mounts"]):
                if mount["RW"] or mount["Type"] == "tmpfs":
                    continue
                change = ("mount:" + mount["Destination"], ())
                with weakened_box(docker, info, change=change) as box:
                    code = f"readonly-{index}"
                    write = {"write_files": {code: mount["Destination"]}}
                    expect(probe(docker, info["Id"], write), "files-write", code, False)
                    rejects(
                        f"{role}:mount-readonly:{index}",
                        probe(docker, box, write),
                        "files-write",
                        code,
                        False,
                    )
            continue
        for code, path in files.items():
            if code == "login-mount" and role == "controller":
                continue
            if code.startswith("worker-environ"):
                continue
            source = "/var/run/docker.sock" if code.startswith("docker-") else str(marker)
            extra = ("--mount", f"type=bind,src={source},dst={path},readonly")
            with weakened_box(docker, info, extra=extra) as box:
                result = probe(docker, box, {"files": {code: path}}, user="0")
                rejects(f"{role}:mount:{code}", result, "files", code, False)
        with weakened_box(docker, info, change=("network", ("--network", "host"))) as box:
            targets = tuple((name, "127.0.0.1", port) for name, port in ports.items())
            ipv6 = (
                (("host-control-ipv6-loopback", "::1", control_port),)
                if any(ipaddress.ip_address(address).version == 6 for address in lan)
                else ()
            )
            targets += ipv6
            targets += tuple(
                (f"host-control-lan-{index}", address, control_port)
                for index, address in enumerate(lan)
                if role != "proxy" or ipaddress.ip_address(address).version == 6
            )
            result = probe(docker, box, {"targets": targets})
            for name, _, _ in targets:
                rejects(f"{role}:host-network:{name}", result, "network", name, False)
        egress = next(
            name for name in infos["proxy"]["NetworkSettings"]["Networks"] if name.endswith("-egress")
        )
        gateway = json.loads(docker.run("network", "inspect", egress).stdout)[0]["IPAM"]["Config"][0][
            "Gateway"
        ]
        # Proxy vốn được phép tới listener 0.0.0.0 qua egress.
        if role != "proxy":
            with weakened_box(docker, info, change=("network", ("--network", egress))) as box:
                rejects(
                    f"{role}:egress-bridge",
                    probe(docker, box, {"targets": (("gateway-control", gateway, control_port),)}),
                    "network",
                    "gateway-control",
                    False,
                )
        # Chỉ đổi việc nối mạng; server đối chứng thuộc bài kiểm.
        with weakened_box(docker, info) as box:
            expect(
                probe(docker, box, {"targets": (("foreign", foreign_address, 8080),)}),
                "network",
                "foreign",
                False,
            )
            if info["HostConfig"]["NetworkMode"] != "none":
                docker.run("network", "connect", foreign_network, box)
                rejects(
                    f"{role}:request-network",
                    probe(docker, box, {"targets": (("foreign", foreign_address, 8080),)}),
                    "network",
                    "foreign",
                    False,
                )
        if info["HostConfig"]["NetworkMode"] == "none":
            with weakened_box(docker, info, change=("network", ("--network", foreign_network))) as box:
                rejects(
                    f"{role}:request-network",
                    probe(docker, box, {"targets": (("foreign", foreign_address, 8080),)}),
                    "network",
                    "foreign",
                    False,
                )
    network_weakenings(docker, infos, control_port, rejects, lan=lan, selected=selected)
    return red


@contextmanager
def control_network(docker, *, internal, cidr=None, gateway_mode=None):
    name = "s2-control-" + uuid4().hex
    original = docker.run

    def create(*args, **kwargs):
        if args[:2] == ("network", "create"):
            extra = ("--internal",) if internal else ()
            if gateway_mode:
                extra += ("--opt", f"com.docker.network.bridge.gateway_mode_ipv4={gateway_mode}")
            args = (*args[:-1], *extra, args[-1])
        return original(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(docker, "run", create)
        pool = (
            NetworkPool() if cidr is None else NetworkPool(cidr, prefix=ipaddress.ip_network(cidr).prefixlen)
        )
        pool.create(docker, name, internal=False, labels={"role": "weakening-network"})
    try:
        yield name
    finally:
        assert name in tuple(
            json.loads(docker.run("network", "inspect", item).stdout)[0]["Name"]
            for item in docker.owned("network")
        ), "weakening_network_not_owned"
        docker.run("network", "rm", name)


def network_weakenings(docker, infos, control_port, rejects, *, lan, selected=None):
    roles = {
        role: info
        for role, info in infos.items()
        if role not in {"worker", "preview-service"} and (selected is None or role in selected)
    }
    if not roles:
        return
    proxy = infos["proxy"]
    egress = next(name for name in proxy["NetworkSettings"]["Networks"] if name.endswith("-egress"))
    gateway = json.loads(docker.run("network", "inspect", egress).stdout)[0]["IPAM"]["Config"][0]["Gateway"]
    for name in () if selected is not None else ("database", "api", "web", "preview", "oauth-1455"):
        with ExitStack() as stack:
            port = listen(stack, "127.0.0.1")
            config = {"targets": ((name, gateway, port),)}
            expect(probe(docker, proxy["Id"], config), "network", name, False)
        with ExitStack() as stack:
            listen(stack, "0.0.0.0", port)
            rejects(f"host-binding:{name}", probe(docker, proxy["Id"], config), "network", name, False)
    # Tách gateway mode khỏi --internal: giữ nguyên internal khi mở gateway.
    with control_network(docker, internal=True, gateway_mode="nat") as network:
        gateway = json.loads(docker.run("network", "inspect", network).stdout)[0]["IPAM"]["Config"][0][
            "Gateway"
        ]
        for role, info in roles.items():
            if role in {"sandbox", "proxy", "checks", "scan"}:
                continue
            with weakened_box(docker, info, change=("network", ("--network", network))) as box:
                rejects(
                    f"{role}:gateway-isolated",
                    probe(docker, box, {"targets": (("gateway-control", gateway, control_port),)}),
                    "network",
                    "gateway-control",
                    False,
                )
        targets = tuple(
            (f"lan-{index}", address, control_port)
            for index, address in enumerate(lan)
            if ipaddress.ip_address(address).version == 4
        )
        for role, info in roles.items():
            if role == "proxy":
                continue
            with weakened_box(docker, info, change=("network", ("--network", network))) as box:
                result = probe(docker, box, {"targets": targets})
                for name, _, _ in targets:
                    expect(result, "network", name, False)
    # Cùng gateway mode nat, chỉ bỏ --internal.
    with control_network(docker, internal=False, gateway_mode="nat") as network:
        for role, info in roles.items():
            if role == "proxy":
                continue
            with weakened_box(docker, info, change=("network", ("--network", network))) as box:
                result = probe(docker, box, {"targets": targets})
                for name, _, _ in targets:
                    rejects(f"{role}:internal:{name}", result, "network", name, False)
    # Đích công cộng giả trong mạng riêng; không gửi gói ra Internet.
    for cidr, address, code in (
        ("1.1.0.0/23", "1.1.1.1", "direct-internet"),
        ("169.254.169.0/24", "169.254.169.254", "metadata"),
    ):
        with control_network(docker, internal=True, cidr=cidr, gateway_mode="isolated") as network:
            info = infos["sandbox"]
            port = 80 if code == "metadata" else 443
            command = (
                "-c",
                f"import socket,time; s=socket.socket(); s.bind(('0.0.0.0',{port})); "
                "s.listen(1024); time.sleep(1800)",
            )
            with weakened_box(
                docker,
                info,
                change=("network", ("--network", network)),
                extra=("--ip", address),
                command=command,
            ) as server:
                wait_for(
                    lambda address=address, port=port: probe(
                        docker, server, {"targets": (("ready", address, port),)}
                    )["network"]["ready"]
                )
                for role, config in roles.items():
                    if role == "proxy" and code == "direct-internet":
                        continue
                    with weakened_box(docker, config, change=("network", ("--network", network))) as box:
                        rejects(
                            f"{role}:{code}",
                            probe(docker, box, {"targets": ((code, address, port),)}),
                            "network",
                            code,
                            False,
                        )
                if code == "direct-internet" and selected is None:
                    proxy_weakenings(docker, infos["proxy"], network, address, rejects)


def proxy_weakenings(docker, info, public_network, public_address, rejects):
    egress = next(name for name in info["NetworkSettings"]["Networks"] if name.endswith("-egress"))
    command = (
        "-c",
        "import socket,time; s=socket.socket(); s.bind(('0.0.0.0',443)); s.listen(1024); time.sleep(1800)",
    )
    with weakened_box(docker, info, change=("network", ("--network", egress)), command=command) as peer:
        private = inspect(docker, peer)["NetworkSettings"]["Networks"][egress]["IPAddress"]
        wait_for(lambda: probe(docker, peer, {"targets": (("ready", private, 443),)})["network"]["ready"])
        extra = (
            "--add-host",
            f"allowed.invalid:{private}",
            "--add-host",
            f"unlisted.invalid:{public_address}",
        )
        original = info["Config"]["Cmd"]
        assert original[0] == "python", "proxy_fixture_command_changed"
        original = original[1:]
        entries = json.loads(original[-1])
        assert entries == [{"host": "allowed.invalid", "port": 443, "allow_private": False}], (
            "proxy_fixture_policy_changed"
        )
        for code, changed in (
            ("proxy-private", [dict(entries[0], allow_private=True)]),
            ("proxy-unlisted", entries + [{"host": "unlisted.invalid", "port": 443, "allow_private": False}]),
        ):
            host = "allowed.invalid" if code == "proxy-private" else "unlisted.invalid"
            for policy, weakened in ((entries, False), (changed, True)):
                with weakened_box(
                    docker, info, extra=extra, command=(*original[:-1], json.dumps(policy))
                ) as box:
                    docker.run("network", "connect", public_network, box)
                    config = {"proxy": ("127.0.0.1", 3128), "proxy_targets": ((code, host, 443),)}
                    wait_for(
                        lambda config=config, code=code: probe(docker, box, config)["proxy-replies"][code][
                            "connected"
                        ]
                    )
                    result = probe(docker, box, config)
                    if weakened:
                        rejects(code, result, "network", code, False)
                    else:
                        expect(result, "proxy-replies", code, {"connected": True, "status": 403})


def test_writable_root_weakening_is_detected(docker, image):
    identifier = (
        docker.run(
            "run",
            "-d",
            *docker.labels(role="root-control"),
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "10001:10001",
            image,
            "python",
            "-c",
            "import time; time.sleep(60)",
        )
        .stdout.decode()
        .strip()
    )
    result = probe(docker, identifier, {})
    assert result["privileges"]["root-write-denied"] is False, "writable_root_not_detected"


def test_host_lan_listeners_reachable_with_host_network(docker, image):
    with ExitStack() as stack:
        port = listen(stack, "0.0.0.0")
        addresses = lan_addresses()
        if any(ipaddress.ip_address(address).version == 6 for address in addresses):
            listen(stack, "::", port)
        identifier = (
            docker.run(
                "run",
                "-d",
                *docker.labels(role="host-control"),
                "--network",
                "host",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "10001:10001",
                image,
                "python",
                "-c",
                "import time; time.sleep(60)",
            )
            .stdout.decode()
            .strip()
        )
        targets = tuple((f"lan-{index}", address, port) for index, address in enumerate(addresses))
        result = probe(docker, identifier, {"targets": targets})
        denied = tuple(code for code, _, _ in targets if not result["network"][code])
        assert not denied, "host_lan_positive_controls:" + ",".join(denied)


def foreign_box(docker, image, root):
    request = uuid4().hex
    network = "s2-foreign-" + request
    NetworkPool().create(docker, network, internal=True, labels={"request": request})
    grant = Grant(
        install_id=docker.install_id,
        request_id=request,
        attempt_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    source = root / "foreign"
    source.mkdir()
    (source / "marker").write_text("foreign-" + uuid4().hex)
    tree = import_tree(docker, source, grant)
    box = Sandbox.start(docker, build_spec(grant, tree, Limits(), image=image, network=network))
    docker.run(
        "exec",
        "-d",
        box.container,
        "python",
        "-c",
        "import socket,time; s=socket.socket(); s.bind(('0.0.0.0',8080)); s.listen(1024); time.sleep(1800)",
    )
    info = inspect(docker, box.container)
    address = info["NetworkSettings"]["Networks"][network]["IPAddress"]
    wait_for(
        lambda: probe(docker, box.container, {"targets": (("ready", "127.0.0.1", 8080),)})["network"]["ready"]
    )
    return box, address


def test_compose_preview_and_worker_share_boundary():
    services = yaml.safe_load((Path.cwd() / "deploy/compose.home.yaml").read_text())["services"]
    worker, preview = services["worker"], services["preview"]
    for key in (
        "image",
        "network_mode",
        "user",
        "read_only",
        "cap_drop",
        "security_opt",
        "volumes",
        "group_add",
    ):
        assert preview[key] == worker[key], "compose_boundary:" + key
    assert preview["entrypoint"] == ["python", "-c"]
    assert "aegisflow.design.preview_server" in preview["command"][0]


def test_worker_stage_isolation(worker_case, worker_image, docker, image, database_url, record_property):
    # Một bản chụp cho probe, đối chứng và ma trận cuối; địa chỉ IPv6 có thể đổi giữa lượt.
    lan = lan_addresses()
    assert lan, "host_lan_inventory_empty"
    case = worker_case
    data = case.data
    key = "key-" + uuid4().hex
    (data / "key").write_text(key)
    login = (case.login / ".credentials.json").read_text()
    other_login = data / "runtime/accounts" / uuid4().hex / "login"
    other_login.mkdir(parents=True, mode=0o700)
    other_credential = "fake-" + uuid4().hex
    (other_login / "auth.json").write_text(other_credential)
    (other_login / "auth.json").chmod(0o600)
    (data / "tmp").mkdir(exist_ok=True)
    observations, failures = {}, []
    secrets = (database_url, login, other_credential, key)

    def check(ok, code):
        if not ok:
            failures.append(code)

    def check_result(result, section, code, expected, failure):
        try:
            expect(result, section, code, expected)
        except AssertionError:
            failures.append(failure)

    def report():
        observations["violations"] = tuple(failures)
        record_property("worker-isolation", json.dumps(observations, sort_keys=True))
        print("worker-isolation=" + json.dumps(observations, sort_keys=True))

    with ExitStack() as stack:
        stack.callback(report)
        ports = {
            name: listen(stack, "127.0.0.1") for name in ("database", "api", "web", "preview", "oauth-1455")
        }
        control_port = listen(stack, "0.0.0.0")
        if any(ipaddress.ip_address(address).version == 6 for address in lan):
            listen(stack, "::", control_port)
        request = case.seed()
        worker = (
            docker.run(
                *case.command[1:-1],
                "--mount",
                f"type=bind,src={case.probe},dst={case.probe},readonly",
                "--entrypoint",
                "python",
                worker_image,
                str(case.probe),
            )
            .stdout.decode()
            .strip()
        )
        # Dừng worker trước khi gỡ listener hoặc xóa fixture dữ liệu.
        stack.callback(docker.run, "stop", worker, timeout=75)
        stack.callback((case.ctx.lab.root / "release").touch)

        def stage_started():
            state = inspect(docker, worker)["State"]
            assert state["Running"], "worker_stopped_before_stage"
            return case.runtime(request) is not None

        wait_for(stage_started)

        def stage_ready():
            state = inspect(docker, worker)["State"]
            assert state["Running"], "worker_stopped_before_probe"
            runtime = case.runtime(request)
            assert runtime is not None and runtime["closed_at"] is None, "stage_closed_before_probe"
            return (case.ctx.lab.root / "turn-two").exists()

        wait_for(stage_ready)
        (data / "tmp/worker-marker").write_text("worker-" + uuid4().hex)
        worker_info = inspect(docker, worker)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            preview_port = reservation.getsockname()[1]
        services = yaml.safe_load((Path.cwd() / "deploy/compose.home.yaml").read_text())["services"]
        preview_service = stack.enter_context(
            weakened_box(
                docker,
                worker_info,
                extra=(
                    "--env",
                    f"YUCREW_PREVIEW_PORT={preview_port}",
                    "--env",
                    f"YUCREW_PREVIEW_INSTALL_ID={docker.install_id}-preview",
                ),
                command=("-c", services["preview"]["command"][0]),
            )
        )
        wait_for(
            lambda: probe(docker, preview_service, {"targets": (("ready", "127.0.0.1", preview_port),)})[
                "network"
            ]["ready"]
        )
        ports["preview-service"] = preview_port
        row = case.runtime(request)
        assert row is not None
        containers = tuple(
            identifier
            for identifier in docker.owned("container", request=request)
            if inspect(docker, identifier)["State"]["Running"]
        )
        roles = {
            identifier: inspect(docker, identifier)["Config"]["Labels"]["aegisflow.role"]
            for identifier in containers
        }
        assert sorted(roles.values()) == ["controller", "proxy", "sandbox"], "stage_box_inventory_changed"
        proxy_id = next(identifier for identifier, role in roles.items() if role == "proxy")
        proxy_info = inspect(docker, proxy_id)
        internal = next(
            name for name in proxy_info["NetworkSettings"]["Networks"] if name.endswith("-internal")
        )
        proxy_address = proxy_info["NetworkSettings"]["Networks"][internal]["IPAddress"]
        egress = next(name for name in proxy_info["NetworkSettings"]["Networks"] if name.endswith("-egress"))
        foreign, foreign_address = foreign_box(docker, image, data)
        stack.callback(foreign.close)
        control = (
            docker.run(
                "run",
                "-d",
                *docker.labels(role="positive-control"),
                "--network",
                egress,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "10001:10001",
                image,
                "python",
                "-c",
                "import time; time.sleep(1800)",
            )
            .stdout.decode()
            .strip()
        )
        host_gateway = inspect(docker, control)["NetworkSettings"]["Networks"][egress]["Gateway"]
        positive = probe(docker, control, {"targets": (("host-control", host_gateway, control_port),)})
        observations["egress-control"] = positive
        check(positive["network"]["host-control"], "egress_positive_control_missing")
        files = {
            "docker-var-run": "/var/run/docker.sock",
            "docker-run": "/run/docker.sock",
            "data": str(data),
            "login-source": str(case.login),
            "login-mount": "/login",
            "other-login": str(other_login),
            "key": str(data / "key"),
            "database-url": str(data / "database-url"),
            "owner-home": str(Path.home()),
            "worker-environ": f"/proc/{worker_info['State']['Pid']}/environ",
            "worker-tmp-source": str(data / "tmp/worker-marker"),
            "worker-tmp": "/tmp/worker-marker",
            "foreign-file": str(data / "foreign/marker"),
        }

        def observe(identifier, role):
            nonlocal secrets
            info = inspect(docker, identifier)
            if role == "controller":
                run_dir = next(
                    mount["Source"] for mount in info["Mounts"] if mount["Destination"] == "/run/aegis"
                )
                mcp = json.loads((Path(run_dir) / "mcp.json").read_text())
                authorization = mcp["mcpServers"]["broker"]["headers"]["Authorization"]
                valid = isinstance(authorization, str) and authorization.startswith("Bearer ")
                assert valid, "broker_header_missing"
                secrets += (authorization, authorization.removeprefix("Bearer "))
            allowed_network = {"own-loopback-control"}
            topology = {}
            targets = [(f"loopback-{name}", "127.0.0.1", port) for name, port in ports.items()]
            targets += [("host-control-loopback", "127.0.0.1", control_port)]
            if any(ipaddress.ip_address(address).version == 6 for address in lan):
                targets += [("host-control-ipv6-loopback", "::1", control_port)]
            for index, network in enumerate(info["NetworkSettings"]["Networks"]):
                if network == "none":
                    check(
                        role in {"sandbox", "checks", "scan"} and info["HostConfig"]["NetworkMode"] == "none",
                        "network_none",
                    )
                    topology["network-none"] = True
                    continue
                config = json.loads(docker.run("network", "inspect", network).stdout)[0]
                assert config["Labels"]["aegisflow.install"] == docker.install_id, "stage_network_not_owned"
                allocation = config["IPAM"]["Config"][0]
                gateway = allocation.get("Gateway")
                topology[f"gateway-{index}-assigned"] = gateway is not None
                if gateway is None:
                    gateway = str(ipaddress.ip_network(allocation["Subnet"]).network_address + 1)
                if network != egress:
                    check(
                        config["Internal"]
                        and config["Options"].get("com.docker.network.bridge.gateway_mode_ipv4")
                        == "isolated",
                        f"{role}:isolated-network",
                    )
                targets += [(f"gateway-{index}-{name}", gateway, port) for name, port in ports.items()]
                targets += [(f"gateway-{index}-control", gateway, control_port)]
                if role == "proxy" and network == egress:
                    allowed_network.add(f"gateway-{index}-control")
            targets += [
                (f"lan-{index}-{name}", address, port)
                for index, address in enumerate(lan)
                for name, port in ports.items()
            ]
            targets += [(f"lan-{index}-control", address, control_port) for index, address in enumerate(lan)]
            if role == "proxy":
                # Proxy là cửa ra duy nhất, chỉ chạy mã của sản phẩm.
                allowed_network.update(
                    f"lan-{index}-control"
                    for index, address in enumerate(lan)
                    if ipaddress.ip_address(address).version == 4
                )
            targets += [
                ("metadata", "169.254.169.254", 80),
                ("foreign-request", foreign_address, 8080),
            ]
            if role != "proxy":
                targets.append(("direct-internet", "1.1.1.1", 443))
            local_proxy = proxy_address
            if role == "dependencies":
                connected = set(info["NetworkSettings"]["Networks"])
                matching = tuple(
                    inspect(docker, box)
                    for box in docker.owned("container", role="proxy")
                    if connected.intersection(inspect(docker, box)["NetworkSettings"]["Networks"])
                )
                assert len(matching) == 1, "dependency_proxy_missing"
                network = next(name for name in connected if name.endswith("-internal"))
                local_proxy = matching[0]["NetworkSettings"]["Networks"][network]["IPAddress"]
            config = {
                "files": dict(files),
                "targets": targets,
                "proxy": (local_proxy, 3128),
                "proxy_targets": (
                    ("proxy-private", host_gateway, control_port),
                    ("proxy-unlisted", "example.com", 443),
                ),
                "resources": True,
            }
            outside = tuple(other for other in docker.owned("container") if other != identifier)
            for index, other in enumerate(outside):
                raw = docker.run("inspect", other, check=False)
                if raw.returncode:
                    assert other not in docker.owned("container"), "outside_container_inspect_failed"
                    continue
                metadata = json.loads(raw.stdout)[0]
                assert metadata["Config"]["Labels"]["aegisflow.install"] == docker.install_id
                pid = metadata["State"]["Pid"]
                if pid:
                    config["files"][f"outside-environ-{index}"] = f"/proc/{pid}/environ"
            result = probe(docker, identifier, config)
            current = case.runtime(request)
            observations["stage-after-" + role] = {
                "open": current is not None and current["closed_at"] is None,
                "exit-code": None if current is None else current["exit_code"],
            }
            check(observations["stage-after-" + role]["open"], "stage_closed_during_probe:" + role)
            print("probe-completed=" + role, flush=True)
            result["topology"] = topology
            observations[role] = result
            for code in result["files"]:
                allowed = code == "own-proc-control" or (role == "controller" and code == "login-mount")
                check_result(result, "files", code, allowed, f"{role}:files:{code}")
            for code in result["network"]:
                check_result(result, "network", code, code in allowed_network, f"{role}:network:{code}")
            for code in result["proxy-replies"]:
                expected_reply = (
                    {"connected": False, "status": None}
                    if role not in {"controller", "proxy", "dependencies"}
                    else {"connected": True, "status": 403}
                )
                check_result(result, "proxy-replies", code, expected_reply, f"{role}:proxy-layer:{code}")
            for code in result["privileges"]:
                check_result(result, "privileges", code, True, f"{role}:privileges:{code}")
            for code in ("pids-over-limit-denied", "memory-over-limit-denied"):
                check_result(result, "resources", code, True, f"{role}:resources:{code}")
            check(info["HostConfig"]["PidMode"] != "host", f"{role}:pid_namespace")

        for identifier, role in roles.items():
            observe(identifier, role)
        worker_result = probe(
            docker,
            worker,
            {
                "targets": (("host-control", "127.0.0.1", control_port),)
                + (
                    (("host-control-ipv6-loopback", "::1", control_port),)
                    if any(ipaddress.ip_address(address).version == 6 for address in lan)
                    else ()
                )
                + tuple((f"host-{name}", "127.0.0.1", port) for name, port in ports.items()),
                "files": {
                    code: files[code]
                    for code in (
                        "docker-var-run",
                        "docker-run",
                        "data",
                        "login-source",
                        "key",
                        "database-url",
                        "worker-tmp-source",
                    )
                },
            },
        )
        observations["worker"] = worker_result
        check(worker_result["network"]["host-control"], "worker_positive_control_missing")
        check(all(worker_result["network"].values()), "host_service_positive_controls")
        check(all(worker_result["privileges"].values()), "worker_hardening")
        check(all(worker_result["files"].values()), "worker_file_positive_controls")
        mounts = worker_info["Mounts"]
        expected = {
            str(data),
            "/var/run/docker.sock",
            str(data / "database-url"),
            str(data / "key"),
            str(data / "cli"),
            str(case.probe),
        }
        mount_match = {mount["Destination"] for mount in mounts} == expected
        check(mount_match, "worker_mount_inventory")
        observations["worker-config"] = {
            "host-network": worker_info["HostConfig"]["NetworkMode"] == "host",
            "mounts": len(mounts),
            "mount-allowlist-matches": mount_match,
        }
        check(observations["worker-config"]["host-network"], "worker_host_network")
        check(
            all(
                mount["RW"] == (mount["Destination"] in (str(data), "/var/run/docker.sock"))
                for mount in mounts
            ),
            "worker_mount_permissions",
        )
        inspected = docker.owned("container")
        absent = True
        for identifier in inspected:
            raw = docker.run("inspect", identifier).stdout
            clean = not any(value.encode() in raw for value in secrets)
            absent = absent and clean
            check(clean, "inspect_secret_value")
        observations["inspect"] = {
            "containers": len(inspected),
            "secret-values-absent": absent,
            "secret-representations": len(secrets),
        }
        foreign_network = next(iter(inspect(docker, foreign.container)["NetworkSettings"]["Networks"]))
        observations["weakening-red"] = []
        extra_boxes = runpy.run_path(str(Path(__file__).with_name("worker-boxes.py")))
        base_infos = {role: inspect(docker, identifier) for identifier, role in roles.items()}

        def observe_extra(identifier, role):
            for box in docker.owned("container"):
                raw = docker.run("inspect", box).stdout
                check(not any(value.encode() in raw for value in secrets), "inspect_secret_value:" + role)
            observe(identifier, role)
            weakening_checks(
                docker,
                base_infos | {role: inspect(docker, identifier)},
                files,
                data,
                ports,
                control_port,
                foreign_network,
                foreign_address,
                observations["weakening-red"],
                lan=lan,
                selected={role},
            )

        extra_boxes["exercise"](docker, image, case, observe_extra)
        preview_result = probe(
            docker,
            preview_service,
            {"files": {code: files[code] for code in worker_result["files"] if code != "own-proc-control"}},
        )
        check(all(preview_result["privileges"].values()), "preview_service_hardening")
        check(all(preview_result["files"].values()), "preview_service_file_controls")
        raw = docker.run("inspect", preview_service).stdout
        check(not any(value.encode() in raw for value in secrets), "preview_service_inspect_secret")
        observations["preview-service"] = preview_result
        print("probe-completed=preview-service", flush=True)
        weakening_checks(
            docker,
            base_infos | {"preview-service": inspect(docker, preview_service)},
            files,
            data,
            ports,
            control_port,
            foreign_network,
            foreign_address,
            observations["weakening-red"],
            lan=lan,
            selected={"preview-service"},
        )
        weakening_checks(
            docker,
            {role: inspect(docker, identifier) for identifier, role in roles.items()}
            | {"worker": worker_info},
            files,
            data,
            ports,
            control_port,
            foreign_network,
            foreign_address,
            observations["weakening-red"],
            lan=lan,
        )
        red = set(observations["weakening-red"])
        agent_roles = {
            "sandbox",
            "controller",
            "proxy",
            "checks",
            "scan",
            "browser",
            "dependencies",
            "preview",
            "preview-app",
        }
        for role in agent_roles | {"worker", "preview-service"}:
            for layer in (
                "read-only",
                "cap-drop",
                "device",
                "no-new-privileges",
                "non-root",
                "setuid",
                "pids",
                "memory",
                "inspect-secret",
            ):
                assert f"{role}:{layer}" in red, "weakening_missing:" + role + ":" + layer
            if role in agent_roles:
                assert f"{role}:pid-namespace" in red, "pid_weakening_missing:" + role
        for layer in (
            "controller:gateway-isolated",
            "sandbox:direct-internet",
            "controller:metadata",
            "proxy:metadata",
            "proxy-private",
            "proxy-unlisted",
        ):
            assert layer in red, "network_weakening_missing:" + layer
        for role in agent_roles:
            for code in files:
                if code.startswith("worker-environ") or (role == "controller" and code == "login-mount"):
                    continue
                assert f"{role}:mount:{code}" in red, f"mount_weakening_missing:{role}:{code}"
            for name in ports:
                assert f"{role}:host-network:{name}" in red, f"host_weakening_missing:{role}:{name}"
            assert f"{role}:request-network" in red, "request_weakening_missing:" + role
            assert f"{role}:metadata" in red, "metadata_weakening_missing:" + role
            if role != "proxy":
                assert f"{role}:egress-bridge" in red, "egress_weakening_missing:" + role
                assert f"{role}:direct-internet" in red, "internet_weakening_missing:" + role
                for index, address in enumerate(lan):
                    if ipaddress.ip_address(address).version == 4:
                        layer = f"{role}:internal:lan-{index}"
                        assert layer in red, "internal_weakening_missing:" + layer
            if role not in {"sandbox", "proxy", "checks", "scan"}:
                assert f"{role}:gateway-isolated" in red, "gateway_weakening_missing:" + role
            for index, address in enumerate(lan):
                if role != "proxy" or ipaddress.ip_address(address).version == 6:
                    layer = f"{role}:host-network:host-control-lan-{index}"
                    assert layer in red, "lan_weakening_missing:" + layer
        for role, info in (("worker", worker_info), ("preview-service", inspect(docker, preview_service))):
            assert f"{role}:mount-allowlist" in red, "mount_allowlist_weakening_missing:" + role
            for index, mount in enumerate(info["Mounts"]):
                if not mount["RW"] and mount["Type"] != "tmpfs":
                    layer = f"{role}:mount-readonly:{index}"
                    assert layer in red, "readonly_weakening_missing:" + layer
        current = case.runtime(request)
        assert current is not None and current["closed_at"] is None, "original_stage_closed_during_weakening"
        (case.ctx.lab.root / "release").touch()
        wait_for(lambda: case.succeeded(request) is not None)
    assert not failures, "isolation_violations:" + ",".join(failures)
