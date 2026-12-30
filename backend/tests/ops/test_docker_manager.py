import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from aegisflow.ops.docker import Manager, ManagerError


def test_cleanup_candidates_respect_age_and_foreign_image_usage():
    docker = RecordingDocker(())
    docker.run = lambda *args, **kwargs: subprocess.CompletedProcess(
        args, 0, b"foreign\n" if "ancestor=sha256:used" in args else b"", b""
    )
    manager = Manager(docker)
    old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    recent = datetime.now(UTC).isoformat()
    label = {"aegisflow.install": docker.install_id}
    containers = [
        {
            "Id": ident,
            "Name": "/box",
            "Config": {"Labels": label},
            "Image": "x",
            "State": {"Status": "exited", "Running": False, "FinishedAt": when},
        }
        for ident, when in (("old", old), ("new", recent), ("invalid", "bad"))
    ]
    images = [
        {"Id": ident, "Config": {"Labels": label}, "Created": when}
        for ident, when in (("sha256:free", old), ("sha256:used", old), ("sha256:new", recent))
    ]
    networks = [
        {"Id": ident, "Name": ident, "Labels": label, "Created": when}
        for ident, when in (("oldnet", old), ("newnet", recent))
    ]
    assert {i["id"] for i in manager._items(containers, images, networks)} == {"old", "sha256:free", "oldnet"}


def test_cleanup_invalidates_storage_cache():
    manager = Manager(RecordingDocker(()))
    manager._storage_last = 1.0
    manager.cleanup_list = lambda: {"digest": "x", "items": [{"id": "abc", "kind": "container"}]}
    manager.cleanup("x", ("abc",))
    assert manager._storage_last is None


class RecordingDocker:
    install_id = "test-install"

    def __init__(self, matches=("abc123",)):
        self.matches = matches
        self.calls = []

    def run(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "ps":
            output = "\n".join(self.matches)
        elif args[0] == "inspect":
            output = json.dumps(
                [
                    {
                        "Id": "abc123",
                        "Config": {
                            "Labels": {
                                "aegisflow.install": "test-install",
                                "com.docker.compose.service": "worker",
                            }
                        },
                    }
                ]
            )
        else:
            output = ""
        return subprocess.CompletedProcess(args, 0, output.encode(), b"")


def test_service_action_uses_only_discovered_labelled_container():
    docker = RecordingDocker()
    Manager(docker).service_action("worker", "restart")
    assert docker.calls[-1] == ("restart", "abc123")
    assert "label=aegisflow.install=test-install" in docker.calls[0]
    assert "label=com.docker.compose.service=worker" in docker.calls[0]


def test_multiple_containers_fail_closed():
    docker = RecordingDocker(("abc123", "def456"))
    with pytest.raises(ManagerError):
        Manager(docker).service_action("worker", "restart")
    assert all(call[0] != "restart" for call in docker.calls)


def test_service_and_action_are_allowlisted():
    docker = RecordingDocker()
    with pytest.raises(ManagerError):
        Manager(docker).service_action("database", "stop")
    with pytest.raises(ManagerError):
        Manager(docker).service_action("worker", "exec")
    assert docker.calls == []


def test_status_missing_services_and_logs_are_masked():
    docker = RecordingDocker(())
    result = Manager(docker).status()
    assert len(result["services"]) == 7
    assert all(service["state"] == "missing" for service in result["services"])


def test_cleanup_rejects_changed_listing():
    docker = RecordingDocker(())
    with pytest.raises(ManagerError, match="cleanup_changed"):
        Manager(docker).cleanup("wrong", ("abc123",))
    assert all(call[0] not in ("rm",) for call in docker.calls)


def test_status_inspects_services_once_and_stats_failure_is_nonfatal():
    class StatusDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "inspect":
                self.calls.append(args)
                obj = {
                    "Id": "abc123",
                    "Config": {
                        "Labels": {
                            "aegisflow.install": self.install_id,
                            "com.docker.compose.service": "worker",
                        },
                        "Image": "example/worker:1@sha256:abc",
                    },
                    "State": {"Running": True, "Status": "running", "StartedAt": "2026-12-29T00:00:00Z"},
                    "RestartCount": 0,
                }
                return subprocess.CompletedProcess(args, 0, json.dumps([obj]).encode(), b"")
            if args[0] == "stats":
                from aegisflow.runtime.docker import DockerError

                self.calls.append(args)
                raise DockerError("docker_failed")
            return super().run(*args, **kwargs)

    docker = StatusDocker()
    services = Manager(docker).status()["services"]
    worker = next(item for item in services if item["id"] == "worker")
    assert worker["state"] == "running"
    assert worker["image"] == "example/worker:1"
    assert worker["version"] == "1"
    assert worker["cpuPercent"] is None
    assert [call[0] for call in docker.calls] == [
        "ps",
        "inspect",
        "stats",
        "ps",
        "inspect",
        "image",
        "network",
        "ps",
        "inspect",
        "image",
        "network",
    ]


def test_logs_preserve_streams_and_strip_escapes():
    class LogDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "logs":
                self.calls.append(args)
                return subprocess.CompletedProcess(
                    args, 0, b"2026-12-29T00:00:00Z hello\n", b"2026-12-29T00:00:01Z \x1b[31merror\x1b[0m\n"
                )
            return super().run(*args, **kwargs)

    docker = LogDocker()
    result = Manager(docker).logs("worker", 200)
    assert [line["stream"] for line in result["lines"]] == ["stdout", "stderr"]
    assert result["lines"][1]["text"] == "error"
    assert docker.calls[-1] == ("logs", "--timestamps", "--tail", "200", "abc123")


def test_cleanup_inventory_and_revalidation():
    class InventoryDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            label = {"aegisflow.install": self.install_id}
            containers = [
                {
                    "Id": "aaa",
                    "Name": "/old",
                    "Config": {"Labels": label, "Image": "old"},
                    "Image": "sha256:used",
                    "State": {"Running": False, "Status": "exited", "FinishedAt": "2026-01-01T00:00:00Z"},
                    "SizeRw": 7,
                    "Created": "2026-01-01",
                },
                {
                    "Id": "bbb",
                    "Name": "/live",
                    "Config": {"Labels": label, "Image": "live"},
                    "Image": "sha256:live",
                    "State": {"Running": True, "Status": "running"},
                },
                {
                    "Id": "ccc",
                    "Name": "/foreign",
                    "Config": {"Labels": {}, "Image": "other"},
                    "Image": "sha256:foreign",
                    "State": {"Running": False, "Status": "exited"},
                },
            ]
            images = [
                {
                    "Id": "sha256:used",
                    "RepoTags": ["old:latest"],
                    "Config": {"Labels": label},
                    "Size": 10,
                    "Created": "2026-01-01T00:00:00Z",
                },
                {
                    "Id": "sha256:free",
                    "RepoTags": ["unused:latest"],
                    "Config": {"Labels": label},
                    "Size": 20,
                    "Created": "2026-01-01T00:00:00Z",
                },
            ]
            networks = [
                {
                    "Id": "ddd",
                    "Name": "free",
                    "Labels": label,
                    "Containers": {},
                    "Created": "2026-01-01T00:00:00Z",
                },
                {"Id": "eee", "Name": "busy", "Labels": label, "Containers": {"bbb": {}}},
            ]
            if "ancestor=sha256:free" in args:
                out = ""
            elif args[:2] == ("ps", "-aq"):
                out = "aaa\nbbb"
            elif args[0] == "inspect":
                out = json.dumps(containers[:2])
            elif args[:2] == ("image", "ls"):
                out = "sha256:used\nsha256:free"
            elif args[:2] == ("image", "inspect"):
                out = json.dumps(images)
            elif args[:2] == ("network", "ls"):
                out = "ddd\neee"
            elif args[:2] == ("network", "inspect"):
                out = json.dumps(networks)
            else:
                out = ""
            return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    docker = InventoryDocker()
    manager = Manager(docker)
    listing = manager.cleanup_list()
    assert {item["id"] for item in listing["items"]} == {"aaa", "sha256:free", "ddd"}
    assert manager.images_bytes() == 30
    assert manager.cleanable_bytes() == 27
    result = manager.cleanup(listing["digest"], ("aaa", "sha256:free", "ddd", "bbb"))
    assert set(result["removed"]) == {"aaa", "sha256:free", "ddd"}
    assert result["notRemoved"] == ["bbb"]
    assert all(
        call[0]
        in {"ps", "inspect", "stats", "logs", "restart", "stop", "start", "image", "network", "system", "rm"}
        and not ({"-f", "prune", "volume"} & set(call))
        for call in docker.calls
    )


def test_logs_merge_and_keep_newest():
    class LogDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "logs":
                return subprocess.CompletedProcess(
                    args, 0, b"2026-12-29T00:00:02Z later\ncontinuation\n", b"2026-12-29T00:00:01Z earlier\n"
                )
            return super().run(*args, **kwargs)

    result = Manager(LogDocker()).logs("worker", 1000)
    assert [line["text"] for line in result["lines"]] == ["earlier", "later", "continuation"]


def test_duplicate_service_does_not_hide_other_services():
    class DuplicateDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "ps":
                return subprocess.CompletedProcess(args, 0, b"aaa\nbbb\nccc", b"")
            if args[0] == "inspect":
                objects = [
                    {
                        "Id": ident,
                        "Config": {
                            "Labels": {
                                "aegisflow.install": self.install_id,
                                "com.docker.compose.service": service,
                            },
                            "Image": "app:1",
                        },
                        "State": {"Running": False, "Status": "exited", "ExitCode": 0},
                    }
                    for ident, service in (("aaa", "worker"), ("bbb", "worker"), ("ccc", "api"))
                ]
                return subprocess.CompletedProcess(args, 0, json.dumps(objects).encode(), b"")
            return super().run(*args, **kwargs)

    services = {v["id"]: v for v in Manager(DuplicateDocker()).status()["services"]}
    assert services["worker"]["state"] == "failed"
    assert services["worker"]["actions"] == []
    assert services["api"]["state"] == "stopped"


def test_status_reports_storage_and_logs_keep_newest_bytes():
    docker = RecordingDocker(())
    manager = Manager(docker)
    manager.images_bytes = lambda: 42
    manager.cleanable_bytes = lambda: 9
    assert manager.status()["storage"] == {"imagesBytes": 42, "cleanableBytes": 9}

    class LargeLogs(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "logs":
                return subprocess.CompletedProcess(args, 0, ("x" * (512 * 1024) + "\nnewest\n").encode(), b"")
            return super().run(*args, **kwargs)

    result = Manager(LargeLogs()).logs("worker", 1000)
    assert result["cut"]
    assert result["lines"][-1]["text"] == "newest"
    assert sum(len(line["text"].encode()) for line in result["lines"]) <= 512 * 1024


def test_logs_keep_latest_thousand_lines():
    class ManyLogs(RecordingDocker):
        def run(self, *args, **kwargs):
            if args[0] == "logs":
                raw = "".join(f"2026-12-29T00:00:00Z line-{i}\n" for i in range(1100))
                return subprocess.CompletedProcess(args, 0, raw.encode(), b"")
            return super().run(*args, **kwargs)

    result = Manager(ManyLogs()).logs("worker", 1000)
    assert result["cut"]
    assert len(result["lines"]) == 1000
    assert result["lines"][0]["text"] == "line-100"
    assert result["lines"][-1]["text"] == "line-1099"


def test_inventory_never_inspects_foreign_containers():
    class ForeignDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[0] == "ps":
                out = "foreign" if "--filter" not in args else ""
            elif args[0] == "inspect":
                raise AssertionError("foreign container inspected")
            else:
                out = ""
            return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    docker = ForeignDocker()
    assert Manager(docker).cleanup_list()["items"] == []
    assert not any(call[0] == "inspect" for call in docker.calls)
