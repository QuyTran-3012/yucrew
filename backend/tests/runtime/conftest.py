import os
from collections.abc import Iterator
from uuid import uuid4

import pytest

from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec, ensure_image


def supported_cli_version(cli: str) -> str:
    from aegisflow.usage.cli_versions import load_versions

    prefix = f"{cli}/"
    return next(key.removeprefix(prefix) for key in load_versions() if key.startswith(prefix))


def supported_cli_versions(cli: str) -> tuple[str, ...]:
    from aegisflow.usage.cli_versions import load_versions

    prefix = f"{cli}/"
    return tuple(key.removeprefix(prefix) for key in load_versions() if key.startswith(prefix))


@pytest.fixture(scope="module")
def docker() -> Iterator[Docker]:
    client = Docker(os.environ.get("YUCREW_CONFORMANCE_INSTALL", uuid4().hex))
    try:
        client.run("info", timeout=5)
    except DockerError as error:
        pytest.skip(f"Docker không trả lời: {error.code}")
    try:
        yield client
    finally:
        for kind, command in (
            ("container", ("rm", "-f")),
            ("network", ("network", "rm")),
            ("volume", ("volume", "rm")),
        ):
            for identifier in client.owned(kind):
                client.run(*command, identifier)


@pytest.fixture(scope="module")
def image(docker: Docker) -> str:
    return ensure_image(docker)


@pytest.fixture
def sandbox_factory(docker: Docker, image: str):
    instances: list[Sandbox] = []

    def create(*, writable: bool = False, limits: Limits | None = None) -> Sandbox:
        volume = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
        grant = Grant(
            install_id=docker.install_id,
            attempt_id=uuid4().hex,
            request_id=uuid4().hex,
            generation=1,
            policy_epoch=1,
            writable=writable,
        )
        instance = Sandbox.start(
            docker,
            build_spec(grant, Snapshot(volume=volume, tree_digest="a" * 64), limits or Limits(), image=image),
        )
        instances.append(instance)
        return instance

    try:
        yield create
    finally:
        for instance in instances:
            instance.close()
