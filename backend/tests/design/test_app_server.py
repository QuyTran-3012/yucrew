import time
import uuid
from datetime import UTC, datetime

import pytest

from aegisflow.design.app_server import AppServer
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import UiConfig
from aegisflow.runtime.dependencies import Dependencies
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Limits, Snapshot, ensure_image


@pytest.fixture
def lab():
    docker = Docker("app-test-" + uuid.uuid4().hex)
    image = ensure_image(docker, "node.Dockerfile")
    network = (
        docker.run("network", "create", "--internal", *docker.labels(role="test-network"), docker.install_id)
        .stdout.decode()
        .strip()
    )
    volume = docker.run("volume", "create", *docker.labels(role="checkout")).stdout.decode().strip()
    try:
        yield docker, image, network, volume
    finally:
        docker.run("volume", "rm", volume)
        docker.run("network", "rm", network)
        assert not docker.owned("container")
        assert not docker.owned("volume")
        assert not docker.owned("network")


def prepare(
    lab,
    source,
    *,
    build=("node", "-e", "void 0"),
    start=("node", "app.js"),
    env=None,
    deadline=60,
    dependencies=None,
):
    docker, image, network, volume = lab
    script = (
        "const f=require('fs');f.chownSync('/checkout',10001,10001);"
        "f.writeFileSync('/checkout/app.js',f.readFileSync(0))"
    )
    docker.run(
        "run",
        "--rm",
        "--pull",
        "never",
        "-i",
        *docker.labels(role="setup"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={volume},dst=/checkout",
        "--entrypoint",
        "node",
        image,
        "-e",
        script,
        stdin=source.encode(),
    )
    config = UiConfig(
        build=build,
        start=start,
        port=8132,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime.now(UTC),
        states={},
    )
    return AppServer(
        docker,
        config,
        Snapshot(volume=volume, tree_digest="a" * 64),
        env=env or {},
        network=network,
        image=image,
        limits=Limits(),
        deadline_s=deadline,
        dependencies=dependencies,
    )


APP = (
    "require('http').createServer((q,s)=>s.end(process.env.VALUE || 'ok'))"
    ".listen(process.env.PORT,process.env.HOST)"
)


def fetch(lab, origin):
    docker, image, network, _ = lab
    js = "require('http').get(process.argv[1],r=>r.pipe(process.stdout)).on('error',()=>process.exit(1))"
    return docker.run(
        "run",
        "--rm",
        "--pull",
        "never",
        *docker.labels(role="client"),
        "--network",
        network,
        "--entrypoint",
        "node",
        image,
        "-e",
        js,
        origin,
    ).stdout.decode()


def test_success_from_network(lab):
    with prepare(lab, APP) as server:
        assert fetch(lab, server.origin) == "ok"


def test_env_reaches_app(lab):
    with prepare(lab, APP, env={"VALUE": "visible"}) as server:
        assert fetch(lab, server.origin) == "visible"


def test_dependency_volume_is_mounted_read_only_for_build_and_start(lab):
    docker, image, _, _ = lab
    volume = docker.run("volume", "create", *docker.labels(role="dependency-test")).stdout.decode().strip()
    try:
        script = (
            "const f=require('fs');f.mkdirSync('/deps/fixture-dep',{recursive:true});"
            "f.writeFileSync('/deps/fixture-dep/index.js',\"module.exports='mounted'\")"
        )
        docker.run(
            "run",
            "--pull",
            "never",
            "--rm",
            *docker.labels(role="dependency-setup"),
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,src={volume},dst=/deps",
            "--entrypoint",
            "node",
            image,
            "-e",
            script,
        )
        source = (
            "const http=require('http'),value=require('fixture-dep');"
            "http.createServer((q,s)=>s.end(value)).listen(process.env.PORT,process.env.HOST)"
        )
        dependencies = Dependencies(volume=volume, key="a" * 64)
        with prepare(
            lab, source, build=("node", "-e", "require('fixture-dep')"), dependencies=dependencies
        ) as server:
            assert fetch(lab, server.origin) == "mounted"
        assert docker.owned("volume", role="dependency-test") == (volume,)
    finally:
        docker.run("volume", "rm", volume)


def test_checkout_unchanged(lab):
    build = ("node", "-e", "require('fs').appendFileSync('app.js',';void 0')")
    with prepare(lab, APP, build=build) as server:
        assert fetch(lab, server.origin) == "ok"
    docker, image, _, volume = lab
    output = (
        docker.run(
            "run",
            "--rm",
            "--pull",
            "never",
            *docker.labels(role="verify"),
            "--network",
            "none",
            "--mount",
            f"type=volume,src={volume},dst=/checkout,readonly",
            "--entrypoint",
            "node",
            image,
            "-e",
            "process.stdout.write(require('fs').readFileSync('/checkout/app.js','utf8'))",
        )
        .stdout.decode()
        .strip()
    )
    assert output == APP


def test_build_fails(lab):
    with pytest.raises(DesignRejected, match="app_build_failed"):
        with prepare(lab, APP, build=("node", "-e", "process.exit(2)")):
            pass


def test_build_failure_keeps_the_end_of_its_log_without_secrets(lab):
    script = (
        "console.log('x'.repeat(9000)); console.log('AWS_SECRET=AKIA'+'ABCDEFGHIJKLMNOP');"
        "console.error('\\x1b[31mpage.tsx(3,1): error TS2322\\x1b[0m'); process.exit(2)"
    )
    with pytest.raises(DesignRejected) as raised:
        with prepare(lab, APP, build=("node", "-e", script)):
            pass
    detail = raised.value.detail
    assert detail.endswith("page.tsx(3,1): error TS2322")
    assert "AKIA" not in detail and "\x1b" not in detail and len(detail) <= 4000


def test_app_exits(lab):
    with pytest.raises(DesignRejected, match="app_exited") as raised:
        with prepare(lab, "console.error('no port'); process.exit(2)"):
            pass
    assert raised.value.detail == "no port"


def test_never_listens_deadline(lab):
    start = time.monotonic()
    with pytest.raises(DesignRejected, match="app_not_ready"):
        with prepare(lab, "setInterval(()=>{},1000)", deadline=3):
            pass
    assert time.monotonic() - start < 45  # Docker có thể khựng khi máy bận


def test_ignores_sigterm_and_logs_forever(lab):
    source = "process.on('SIGTERM',()=>{});setInterval(()=>console.log('x'.repeat(1000)),1);" + APP
    with prepare(lab, source) as server:
        assert fetch(lab, server.origin) == "ok"
    assert not lab[0].owned("container", role="app-server")


def test_no_route_outside(lab):
    source = (
        "require('http').createServer((q,s)=>require('net').connect(80,'192.0.2.1')"
        ".on('connect',()=>s.end('connected')).on('error',()=>s.end('blocked'))"
        ".setTimeout(500,function(){this.destroy();s.end('blocked')}))"
        ".listen(process.env.PORT,process.env.HOST)"
    )
    with prepare(lab, source) as server:
        assert fetch(lab, server.origin) == "blocked"


def test_close_twice(lab):
    server = prepare(lab, APP)
    server.__enter__()
    server.close()
    server.close()
    assert not lab[0].owned("container", role="app-server")
    assert not lab[0].owned("volume", role="app-build")


def test_interrupted_create_is_found_again(lab, monkeypatch):
    docker = lab[0]
    server = prepare(lab, APP)
    run = docker.run

    def cut(*args, **kwargs):
        result = run(*args, **kwargs)
        if args[0] == "create":
            raise DockerError("docker_timeout")
        return result

    monkeypatch.setattr(docker, "run", cut)
    with pytest.raises(DesignRejected, match="app_build_failed"):
        server.__enter__()
    assert not docker.owned("container", role="app-server")
