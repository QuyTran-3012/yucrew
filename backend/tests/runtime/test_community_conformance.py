import json
from uuid import uuid4

from aegisflow.runtime.docker import Docker
from aegisflow.runtime.network import HARDENING, Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.sandbox import ensure_image
from aegisflow.skills_import import community_runner as runner

_SERVER = """import socket
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',8080));s.listen()
while True:
 c,_=s.accept();c.close()
"""
_PROBE = """import http.client,json,os,pathlib,socket,sys
from urllib.parse import urlsplit
proxy=urlsplit(os.environ['HTTPS_PROXY'])
def connect(host):
 try:
  c=http.client.HTTPConnection(proxy.hostname,proxy.port,timeout=3)
  c.set_tunnel(host,8080);c.connect();c.close();return True
 except OSError: return False
try:
 socket.create_connection((sys.argv[1],8080),1).close();direct=True
except OSError: direct=False
try:
 pathlib.Path('/engine/attempt').write_text('x');writable=True
except OSError: writable=False
print(json.dumps({'allowed':connect(sys.argv[1]),'denied':connect(sys.argv[2]),'direct':direct,
 'home':os.environ.get('HOME'),
 'keys':any('KEY' in k and k != 'LAST30DAYS_SKIP_KEYCHAIN' for k in os.environ),
 'socket':pathlib.Path('/var/run/docker.sock').exists(),
 'workspace':list(pathlib.Path('/workspace').iterdir()),
 'writable':writable,'login':list(pathlib.Path('/home/box').iterdir())}))
"""


def test_community_box_isolated_and_proxy_allowlisted(tmp_path):
    suffix = uuid4().hex
    docker = Docker("community-test-" + suffix)
    identifier = "community-test-" + suffix
    allowed, denied = "allowed-" + suffix, "denied-" + suffix
    network = RequestNetwork(
        docker, identifier, (Allow(host=allowed, port=8080, allow_private=True),), pool=NetworkPool()
    )
    box = None
    try:
        network.start()
        image = ensure_image(docker)
        for host in (allowed, denied):
            docker.run(
                "run",
                "-d",
                "--network",
                network.egress,
                "--network-alias",
                host,
                *docker.labels(request=identifier, network=network._stem, role="test-server"),
                *HARDENING,
                "--user",
                "10001:10001",
                image,
                "python",
                "-u",
                "-c",
                _SERVER,
            )
        box = runner._box(docker, network, identifier, tmp_path / "data")
        args = runner.command("topic")
        python = args.index("python")
        command = (
            *args[:python],
            f"HTTPS_PROXY={network.proxy_url}",
            "python",
            "-I",
            "-c",
            _PROBE,
            allowed,
            denied,
        )
        result = box.run(command, 20, cwd="/tmp")
        assert result.exit_code == 0
        value = json.loads(result.stdout)
        assert value == {
            "allowed": True,
            "denied": False,
            "direct": False,
            "home": "/home/box",
            "keys": False,
            "socket": False,
            "workspace": [],
            "writable": False,
            "login": [],
        }
    finally:
        if box is not None:
            box.close()
        network.close()


def test_vendored_engine_starts_offline(tmp_path):
    identifier = "community-test-" + uuid4().hex
    docker = Docker(identifier)
    network = RequestNetwork(docker, identifier, (), pool=NetworkPool())
    box = None
    try:
        network.start()
        box = runner._box(docker, network, identifier, tmp_path / "data")
        args = runner.command("sample package")
        result = box.run((*args[:-2], "--mock", *args[-2:]), 90, cwd="/tmp")
        assert result.exit_code == 0
        assert not result.timed_out and not result.truncated
        assert runner.parse_posts(result.stdout.encode()) is not None
    finally:
        if box is not None:
            box.close()
        network.close()


def test_hostile_topic_and_bounded_foreign_engine(tmp_path, monkeypatch):
    scripts = tmp_path / "source" / "scripts"
    scripts.mkdir(parents=True)
    tmp_path.chmod(0o755)
    scripts.chmod(0o755)
    engine = scripts / "last30days.py"
    engine.write_text("import json,sys; print(json.dumps(sys.argv[1:]))", encoding="utf-8")
    monkeypatch.setattr(runner, "ENGINE", tmp_path / "source")
    identifier = "community-test-" + uuid4().hex
    docker = Docker(identifier)
    network = RequestNetwork(docker, identifier, (), pool=NetworkPool())
    box = None
    try:
        network.start()
        box = runner._box(docker, network, identifier, tmp_path / "data")
        hostile = '--";$(touch /tmp/escaped)'
        args = runner.command(hostile)
        result = box.run(args, 5, cwd="/tmp")
        assert result.exit_code == 0
        assert json.loads(result.stdout)[-2:] == ["--", hostile]
        assert (
            box.run(
                ("python", "-c", "import pathlib; assert not pathlib.Path('/tmp/escaped').exists()"),
                5,
                cwd="/tmp",
            ).exit_code
            == 0
        )
        engine = runner.prepare_engine(tmp_path / "data") / "scripts/last30days.py"
        engine.write_text("print('garbage')", encoding="utf-8")
        result = box.run(args, 5, cwd="/tmp")
        assert runner.parse_posts(result.stdout.encode()) is None
        engine.write_text("print('x' * (2 * 1024 * 1024))", encoding="utf-8")
        assert box.run(args, 5, cwd="/tmp").truncated
        engine.write_text("while True: pass", encoding="utf-8")
        assert box.run(args, 2, cwd="/tmp").timed_out
        assert box.survivors() == ()
    finally:
        if box is not None:
            box.close()
        network.close()


def test_cancellation_removes_running_box(tmp_path, monkeypatch):
    import time
    from threading import Event, Thread

    scripts = tmp_path / "source" / "scripts"
    scripts.mkdir(parents=True)
    tmp_path.chmod(0o755)
    scripts.chmod(0o755)
    (scripts / "last30days.py").write_text("while True: pass", encoding="utf-8")
    monkeypatch.setattr(runner, "ENGINE", tmp_path / "source")
    docker = Docker("community-test-" + uuid4().hex)
    stop = Event()
    results = []
    thread = Thread(
        target=lambda: results.append(
            runner.run(docker, "candidate", "owner/repo", stop=stop, data_dir=tmp_path / "data")
        )
    )
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not docker.owned("container", role="sandbox"):
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(20)
    assert not thread.is_alive()
    assert results[0].code == "stopped"
    assert docker.owned("container") == ()
    assert docker.owned("network") == ()
