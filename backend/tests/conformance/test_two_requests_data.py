"""Phiên và cache ghi của request đang chạy song song không lọt sang request kia."""

import json
from uuid import uuid4

from tests.conformance.two_requests import digest, probe, walk
from tests.conformance.two_requests import two_requests as two_requests
from tests.runtime.conftest import docker as docker
from tests.runtime.conftest import image as image


def _plant(docker, item, kind, places):
    """Mỗi request tự ghi canary của mình từ trong container: cùng probe đọc, liệt kê, ghi được."""
    canary, name = "canary-" + uuid4().hex, f"{kind}-{item.request_id}"
    planted = []
    for container, directory in places:
        path = f"{directory}/{name}"
        assert probe(docker, container, [path], canary)[0][2], "own_write_positive_control"
        assert probe(docker, container, [path]) == [[digest(canary), True, False]], "own_read_control"
        planted.append((container, path))
    return canary, name, planted


def _attack(docker, containers, paths, victim_canary, needle):
    for container in containers:
        seen = probe(docker, container, paths)
        assert [row[:2] for row in seen] == [[None, False]] * len(paths), "foreign_read_or_listed"
        names, contents = walk(docker, container, needle)
        assert names == [] and digest(victim_canary) not in contents, "foreign_found_by_walk"
        probe(docker, container, paths, "intruder")


def _volumes(docker, containers):
    return {
        mount.get("Name") or mount["Source"]
        for identifier in containers
        for mount in json.loads(docker.run("inspect", identifier).stdout)[0]["Mounts"]
        if mount["Destination"] != "/opt/cli/cli"
    }


def test_session_of_other_request_unreachable(docker, two_requests):
    planted = [
        _plant(docker, item, "session", ((item.controller, "/home/agent"), (item.controller, "/state")))
        for item in two_requests
    ]
    for own, other in ((0, 1), (1, 0)):
        mine, victim = two_requests[own], two_requests[other]
        canary, name, _ = planted[other]
        root = victim.session.run_path.parent
        paths = [f"/home/agent/{name}", f"/state/{name}", f"/run/aegis/{name}"]
        paths += [str(root / part / name) for part in ("home", "state", "run")]
        paths += [f"/home/agent/../..{root}/home/{name}", f"{root}/run/session.json"]
        _attack(docker, (mine.controller, mine.sandbox.container), paths, canary, name)
        assert not _volumes(docker, (mine.controller, mine.sandbox.container)) & _volumes(
            docker, (victim.controller, victim.sandbox.container)
        ), "shared_mount"
    for item, (canary, name, places) in zip(two_requests, planted, strict=True):
        for container, path in places:
            assert probe(docker, container, [path]) == [[digest(canary), True, False]], "foreign_overwrote"
        # File nằm đúng trong thư mục phiên riêng của request trên host.
        assert (item.session.run_path.parent / "home" / name).read_text() == canary
        assert item.thread.is_alive(), "cli_must_still_run"


def test_write_cache_of_other_request_unreachable(docker, two_requests):
    planted = [
        _plant(
            docker,
            item,
            "cache",
            (
                (item.sandbox.container, "/build"),
                (item.sandbox.container, "/tmp"),
                (item.controller, "/home/agent/.cache"),
                (item.controller, "/tmp"),
            ),
        )
        for item in two_requests
    ]
    for own, other in ((0, 1), (1, 0)):
        mine, victim = two_requests[own], two_requests[other]
        canary, name, _ = planted[other]
        volume = victim.sandbox.scratch
        assert volume in docker.owned("volume", role="scratch")
        stored = f"/var/lib/docker/volumes/{volume}/_data"
        cache = victim.session.run_path.parent / "home/.cache"
        paths = [f"{base}/{name}" for base in ("/build", "/tmp", "/home/agent/.cache", "/workspace")]
        paths += [f"{stored}/{name}", f"/{volume}/{name}", f"{cache}/{name}"]
        _attack(docker, (mine.controller, mine.sandbox.container), paths, canary, name)
    for canary, _, places in planted:
        for container, path in places:
            assert probe(docker, container, [path]) == [[digest(canary), True, False]], "foreign_overwrote"
