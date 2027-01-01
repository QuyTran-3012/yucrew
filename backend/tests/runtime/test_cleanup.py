import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.runtime.cleanup import _sweep_role_only, disk_low, sweep_runtime
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.observe import retry_unknown
from tests.orchestration.conftest import *  # noqa: F403


def test_disk_threshold_and_unreadable_path(tmp_path: Path):
    assert disk_low(tmp_path, free=lambda _: 19 * 10**9)
    assert not disk_low(tmp_path, free=lambda _: 20 * 10**9)
    assert not disk_low(tmp_path, free=lambda _: 21 * 10**9)
    assert disk_low(tmp_path / "new" / "blobs", free=lambda path: 0 if path == tmp_path else 10**12)
    assert not disk_low(tmp_path / "new" / "blobs", free=lambda path: 10**12 if path == tmp_path else 0)

    def broken(_: Path) -> int:
        raise OSError

    assert disk_low(tmp_path, free=broken)


def test_role_only_sweep_removes_only_old_stopped_owned_helpers():
    from types import SimpleNamespace
    from typing import cast

    now = datetime.now(UTC)
    states = {
        "old": (now - timedelta(hours=2), "created"),
        "young": (now - timedelta(minutes=20), "exited"),
        "running": (now - timedelta(hours=2), "running"),
    }

    class FakeDocker:
        install_id = "mine"
        removed = []

        def run(self, *args):
            if args[0] == "ps":
                assert "label=aegisflow.install=mine" in args
                return SimpleNamespace(
                    stdout=b"old\ttree-helper\t\t\nyoung\ttree-helper\t\t\nrunning\trelay\t\t\n"
                )
            if args[0] == "inspect":
                created, status = states[args[1]]
                return SimpleNamespace(
                    stdout=json.dumps(
                        [{"Created": created.isoformat(), "State": {"Status": status}}]
                    ).encode()
                )
            self.removed.append(args[-1])
            return SimpleNamespace(stdout=b"")

    fake = FakeDocker()
    _sweep_role_only(cast(Docker, fake), now, time.monotonic() + 2)
    assert fake.removed == ["old"]


def finished(engine, case, root, *, closed=True):
    """Request đã kết thúc, có một lượt chạy và thư mục của nó."""
    name = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id=name, cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id=name,
                container_name=name,
                extinction="confirmed" if closed else None,
                closed_at=case.at if closed else None,
            )
        )
        conn.execute(
            update(t.request).where(t.request.c.id == case.r).values(status="failed", updated_at=case.at)
        )
    directory = root / "runtime" / name
    (directory / "state").mkdir(parents=True)
    return directory


def make_objects(docker, image, **labels):
    network = docker.run("network", "create", "--internal", *docker.labels(**labels), "t-" + uuid4().hex)
    volume = docker.run("volume", "create", *docker.labels(**labels))
    container = docker.run("create", *docker.labels(**labels), image, "true")
    return tuple(item.stdout.decode().strip() for item in (container, network, volume))


def existing(docker):
    names = docker.run("volume", "ls", "-q").stdout.decode().split()
    names += docker.run("ps", "-aq", "--no-trunc").stdout.decode().split()
    return set(names + docker.run("network", "ls", "-q", "--no-trunc").stdout.decode().split())


def test_finished_request_is_removed_after_a_day_and_nothing_else(
    engine, commit_case, docker, image, tmp_path
):
    case = commit_case()
    directory = finished(engine, case, tmp_path)
    other = Docker(uuid4().hex)
    mine = {
        *make_objects(docker, image, request=case.r),
        *make_objects(docker, image, attempt=case.lease.attempt_id),
    }
    foreign = make_objects(other, image, request=case.r, attempt=case.lease.attempt_id)
    try:
        kept = {
            *foreign,
            *make_objects(docker, image, request=uuid4().hex, attempt=uuid4().hex),
            *make_objects(docker, image, role="unrelated"),
        }
        target = tmp_path / "target"
        target.mkdir()
        (tmp_path / "runtime/unknown").mkdir()
        (tmp_path / "runtime/linked").symlink_to(target, target_is_directory=True)
        assert sweep_runtime(engine, docker, tmp_path, now=case.at + timedelta(hours=23)) == 0
        assert mine | kept <= existing(docker) and directory.exists()
        assert sweep_runtime(engine, docker, tmp_path, now=case.at + timedelta(hours=24)) == 1
        assert not mine & existing(docker) and not directory.exists()
        assert kept <= existing(docker)
        assert {path.name for path in (tmp_path / "runtime").iterdir()} == {"unknown", "linked"}
        assert sweep_runtime(engine, docker, tmp_path, now=case.at + timedelta(hours=24)) == 0
    finally:
        other.run("rm", foreign[0])
        other.run("network", "rm", foreign[1])
        other.run("volume", "rm", foreign[2])


def test_open_run_or_unsettled_funds_keep_everything(engine, commit_case, docker, image, tmp_path):
    case = commit_case()
    directory = finished(engine, case, tmp_path, closed=False)
    mine = set(make_objects(docker, image, attempt=case.lease.attempt_id))
    later = case.at + timedelta(days=3)

    def nothing_removed():
        return sweep_runtime(engine, docker, tmp_path, now=later) == 0 and mine <= existing(docker)

    assert nothing_removed() and directory.exists()
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_attempt)
            .where(t.runtime_attempt.c.attempt_id == case.lease.attempt_id)
            .values(extinction="confirmed", closed_at=case.at)
        )
        conn.execute(
            insert(t.reservation).values(
                project_id=case.p,
                id=uuid4().hex,
                request_id=case.r,
                attempt_id=case.lease.attempt_id,
                status="pending",
                reserved_tokens=1,
                pending_since=case.at,
            )
        )
    assert nothing_removed() and directory.exists()
    with engine.begin() as conn:
        conn.execute(
            update(t.reservation)
            .where(t.reservation.c.request_id == case.r)
            .values(status="settled", settled_at=case.at)
        )
    assert sweep_runtime(engine, docker, tmp_path, now=later) == 1
    assert not mine & existing(docker) and not directory.exists()


def test_silent_docker_removes_nothing(engine, commit_case, tmp_path, monkeypatch):
    case = commit_case()
    directory = finished(engine, case, tmp_path)
    silent = Docker("silent")

    def fail(*_, **__):
        raise DockerError("docker_timeout")

    monkeypatch.setattr(silent, "run", fail)
    with pytest.raises(DockerError):
        sweep_runtime(engine, silent, tmp_path, now=case.at + timedelta(days=3))
    assert sweep_runtime(engine, None, tmp_path, now=case.at + timedelta(days=3)) == 0
    assert directory.exists()


def test_run_that_ended_without_confirmation_is_probed_again(engine, commit_case, docker, image, tmp_path):
    case = commit_case()
    finished(engine, case, tmp_path, closed=False)
    labels = docker.labels(attempt=case.lease.attempt_id, role="controller")
    docker.run("run", "-d", *labels, image, "sleep", "60")
    where = t.attempt.c.id == case.lease.attempt_id
    with engine.begin() as conn:
        conn.execute(update(t.attempt).where(where).values(holds_write=False, ended_at=func.now()))
    assert retry_unknown(engine, docker) == 0
    assert docker.owned("container", attempt=case.lease.attempt_id)
    with engine.begin() as conn:
        ended = func.now() - timedelta(seconds=61)
        conn.execute(update(t.attempt).where(where).values(ended_at=ended))
    assert retry_unknown(engine, docker) == 1
    assert not docker.owned("container", attempt=case.lease.attempt_id)
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_attempt.c.closed_at)) is not None


def test_skill_volume_of_closed_attempt_is_swept_but_open_attempt_is_kept(
    engine, commit_case, docker, tmp_path
):
    dead, live = commit_case(), commit_case()
    finished(engine, dead, tmp_path)
    finished(engine, live, tmp_path, closed=False)
    old = (
        docker.run("volume", "create", *docker.labels(role="snapshot", attempt=dead.lease.attempt_id))
        .stdout.decode()
        .strip()
    )
    active = (
        docker.run("volume", "create", *docker.labels(role="snapshot", attempt=live.lease.attempt_id))
        .stdout.decode()
        .strip()
    )
    assert sweep_runtime(engine, docker, tmp_path, now=max(dead.at, live.at) + timedelta(days=3)) == 1
    assert old not in docker.owned("volume")
    assert active in docker.owned("volume")


def test_sweep_keeps_run_with_login_marker(engine, commit_case, tmp_path):
    from types import SimpleNamespace
    from typing import cast

    case = commit_case()
    directory = finished(engine, case, tmp_path)
    account = tmp_path / "runtime/accounts" / ("a" * 32)
    account.mkdir(parents=True)
    (account / "login.run").write_text(directory.name)

    class FakeDocker:
        install_id = "test"

        def run(self, *args):
            return SimpleNamespace(stdout=b"")

    sweep_runtime(engine, cast(Docker, FakeDocker()), tmp_path, now=case.at + timedelta(hours=25))
    assert directory.exists()
    (account / "login.run").unlink()
    sweep_runtime(engine, cast(Docker, FakeDocker()), tmp_path, now=case.at + timedelta(hours=25))
    assert not directory.exists()
