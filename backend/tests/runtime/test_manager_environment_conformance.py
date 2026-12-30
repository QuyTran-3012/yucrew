"""Đối chứng Docker: gói và database riêng, cùng snapshot, không sửa tài nguyên chung."""

from uuid import uuid4

from aegisflow.runtime.dependencies import dependency_mount, install_dependencies
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec, ensure_image
from tests.runtime.dependency_fixture import dependency_lab, install, request_count

__all__ = ["dependency_lab"]


def test_prepare_environment_keeps_shared_packages_and_database(dependency_lab):
    docker, _, _, _, registry = dependency_lab
    snapshot, args, cached_install = install(dependency_lab)
    image = ensure_image(docker)
    docker.run(
        "run",
        "--rm",
        *docker.labels(role="fixture"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={snapshot.volume},dst=/workspace",
        image,
        "mkdir",
        "/workspace/node_modules",
    )
    shared = cached_install()
    assert shared is not None
    image = ensure_image(docker)
    boxes = []

    def box(packages):
        grant = Grant(
            install_id=docker.install_id,
            attempt_id=uuid4().hex,
            request_id="repair",
            generation=1,
            policy_epoch=0,
            writable=False,
        )
        current = Sandbox.start(
            docker,
            build_spec(grant, snapshot, Limits(), image=image, dependencies=dependency_mount(packages)),
        )
        boxes.append(current)
        return current

    try:
        original = box(shared)
        dirty = original.run(
            (
                "python",
                "-c",
                "import sqlite3; c=sqlite3.connect('/build/test.sqlite');"
                "c.execute('create table original(n integer)');c.commit()",
            ),
            10,
        )
        assert dirty.exit_code == 0
        before = request_count(docker, registry)
        fresh = install_dependencies(docker, snapshot, **args, fresh=True)
        assert fresh is not None and fresh.volume != shared.volume and fresh.key != shared.key
        assert request_count(docker, registry) > before
        repair = box(fresh)
        checked = repair.run(
            (
                "python",
                "-c",
                "import sqlite3; c=sqlite3.connect('/build/test.sqlite');"
                "assert c.execute('select count(*) from sqlite_master').fetchone()==(0,);"
                "c.execute('create table repaired(n integer)');c.commit()",
            ),
            10,
        )
        assert checked.exit_code == 0
        assert (
            original.run(
                (
                    "python",
                    "-c",
                    "import sqlite3;c=sqlite3.connect('/build/test.sqlite');"
                    "assert c.execute('select name from sqlite_master').fetchall()==[('original',)]",
                ),
                10,
            ).exit_code
            == 0
        )
        assert cached_install() == shared
        assert snapshot.volume in docker.owned("volume")
        assert shared.volume in docker.owned("volume", role="dependencies")
    finally:
        for current in boxes:
            current.close()
