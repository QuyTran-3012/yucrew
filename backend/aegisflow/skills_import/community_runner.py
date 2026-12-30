"""Chạy engine cộng đồng trong hộp riêng, không gắn dữ liệu project."""

import hashlib
import shutil
import tempfile
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from aegisflow.contracts.base import Contract
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import HARDENING, Allow, NetworkError, NetworkPool, RequestNetwork
from aegisflow.runtime.sandbox import Sandbox, ensure_image
from aegisflow.skills_import.community import CommunityPost, parse_posts, topic

ENGINE = Path(__file__).resolve().parents[3] / "deploy/vendor/last30days"
HOSTS = (
    "hn.algolia.com",
    "hacker-news.firebaseio.com",
    "api.github.com",
    "www.reddit.com",
    "arctic-shift.photon-reddit.com",
)


class CommunityResult(Contract):
    code: str
    items: tuple[CommunityPost, ...] = ()


def command(value: str) -> tuple[str, ...]:
    return (
        "/usr/bin/env",
        "-i",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "HOME=/home/box",
        "TMPDIR=/tmp",
        "PYTHONDONTWRITEBYTECODE=1",
        "LAST30DAYS_SKIP_KEYCHAIN=1",
        "LAST30DAYS_CONFIG_DIR=",
        "python",
        "-I",
        "-B",
        "/engine/scripts/last30days.py",
        "--emit=json",
        "--json-profile=raw",
        "--quick",
        "--research-only",
        "--search=hackernews,github,reddit",
        "--no-browser-cookies",
        "--",
        value,
    )


def prepare_engine(data_dir: Path) -> Path:
    files = sorted(path for path in ENGINE.rglob("*") if path.is_file())
    digest = hashlib.sha256()
    for path in files:
        digest.update(str(path.relative_to(ENGINE)).encode())
        digest.update(path.read_bytes())
    root = data_dir.resolve() / "runtime" / "community-engine"
    root.mkdir(parents=True, exist_ok=True)
    target = root / digest.hexdigest()
    if not target.exists():
        temporary = Path(tempfile.mkdtemp(dir=root))
        try:
            shutil.copytree(ENGINE, temporary / "engine")
            try:
                (temporary / "engine").rename(target)
            except OSError:
                if not target.is_dir():
                    raise
        finally:
            shutil.rmtree(temporary)
    return target


def _box(docker: Docker, net: RequestNetwork, identifier: str, data_dir: Path) -> Sandbox:
    name = "community-" + uuid4().hex
    args = (
        "create",
        "--pull",
        "never",
        "--name",
        name,
        *docker.labels(request=identifier, attempt=identifier, role="sandbox"),
        "--network",
        net.internal,
        *HARDENING,
        "--tmpfs",
        "/home/box:rw,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700",
        "--user",
        "10001:10001",
        "--mount",
        f"type=bind,src={prepare_engine(data_dir)},dst=/engine,readonly",
        ensure_image(docker),
    )
    try:
        container = docker.run(*args).stdout.decode().strip()
        if container not in docker.owned("container", attempt=identifier, role="sandbox"):
            raise DockerError("docker_failed")
        docker.run("start", container)
        return Sandbox(docker, container, None)
    except BaseException:
        for container in docker.owned("container", attempt=identifier, role="sandbox"):
            docker.run("rm", "-f", container)
        raise


def run(
    docker: Docker, name: str, repository: str, *, data_dir: Path, stop: Event | None = None
) -> CommunityResult:
    identifier = "community-" + uuid4().hex
    stop = stop or Event()
    if stop.is_set():
        return CommunityResult(code="stopped")
    net = RequestNetwork(
        docker, identifier, tuple(Allow(host=host, port=443) for host in HOSTS), pool=NetworkPool()
    )
    box = None
    try:
        net.start()
        box = _box(docker, net, identifier, data_dir)
        if stop.is_set():
            return CommunityResult(code="stopped")
        done = Event()

        def cancel() -> None:
            while not done.wait(0.1):
                if stop.is_set():
                    box.close()
                    return

        watcher = Thread(target=cancel, daemon=True)
        watcher.start()
        try:
            proxy = net.proxy_url
            assert proxy is not None
            args = command(topic(name, repository))
            args = (*args[:7], f"HTTPS_PROXY={proxy}", f"HTTP_PROXY={proxy}", *args[7:])
            output = box.run(args, 90, cwd="/tmp")
        finally:
            done.set()
            watcher.join()
        if stop.is_set():
            return CommunityResult(code="stopped")
        if output.timed_out:
            return CommunityResult(code="timeout")
        if output.truncated:
            return CommunityResult(code="protocol")
        posts = parse_posts(output.stdout.encode())
        if posts is None or (output.exit_code != 0 and not posts):
            return CommunityResult(code="protocol")
        return CommunityResult(code="ok", items=posts)
    except (DockerError, NetworkError, OSError, ValueError):
        return CommunityResult(code="stopped" if stop.is_set() else "protocol")
    finally:
        if box is not None:
            box.close()
        net.close()
