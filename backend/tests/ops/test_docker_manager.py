import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from aegisflow.ops.docker import Manager, ManagerError

pytest_plugins = ("tests.runtime.conftest",)


def test_cleanup_candidates_respect_age_and_foreign_image_usage(monkeypatch):
    monkeypatch.setenv("YUCREW_CERTIFY_IMAGE", "sha256:certified")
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
        for ident, when in (
            ("sha256:free", old),
            ("sha256:used", old),
            ("sha256:new", recent),
            ("sha256:certified", old),
        )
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


class ComposeDocker(RecordingDocker):
    def __init__(self, labels):
        super().__init__(tuple(f"abc{i}" for i in range(len(labels))))
        self.objects = [
            {
                "Id": ident,
                "Name": "/" + ident,
                "Image": "sha256:used",
                "Config": {
                    "Labels": {
                        "aegisflow.install": self.install_id,
                        "com.docker.compose.service": "worker",
                        **extra,
                    },
                    "Image": "worker:1",
                },
                "State": {
                    "Running": True,
                    "Status": "running",
                    "FinishedAt": "2026-01-01T00:00:00Z",
                },
            }
            for ident, extra in zip(self.matches, labels, strict=True)
        ]

    def run(self, *args, **kwargs):
        if args[0] == "inspect":
            self.calls.append(args)
            objects = [obj for obj in self.objects if obj["Id"] in args]
            return subprocess.CompletedProcess(args, 0, json.dumps(objects).encode(), b"")
        return super().run(*args, **kwargs)


@pytest.mark.parametrize("oneoff", ("True", "true", "TRUE"))
def test_service_lookup_ignores_oneoff(oneoff):
    docker = ComposeDocker(({}, {"com.docker.compose.oneoff": oneoff}))
    assert Manager(docker).service_container("worker") == "abc0"


@pytest.mark.parametrize("oneoff", ("True", "true", "TRUE"))
@pytest.mark.parametrize("regular", ({}, {"com.docker.compose.oneoff": "False"}))
def test_oneoff_does_not_replace_service_status_actions_or_logs(oneoff, regular):
    docker = ComposeDocker(({"com.docker.compose.oneoff": oneoff}, regular))
    manager = Manager(docker)
    worker = next(item for item in manager.status()["services"] if item["id"] == "worker")
    assert worker["state"] == "running"
    assert worker["actions"] == ["logs", "restart", "stop"]
    assert next(call for call in docker.calls if call[0] == "stats")[4:] == ("abc1",)
    assert manager.service_container("worker") == "abc1"
    for action in ("start", "stop", "restart"):
        manager.service_action("worker", action)
        assert docker.calls[-1] == (action, "abc1")
    manager.logs("worker", 200)
    assert docker.calls[-1] == ("logs", "--timestamps", "--tail", "200", "abc1")


@pytest.mark.parametrize(
    "labels,state",
    (
        (({"com.docker.compose.oneoff": "True"},), "missing"),
        (({}, {}, {"com.docker.compose.oneoff": "True"}), "failed"),
    ),
)
def test_oneoff_only_or_duplicate_regular_services_fail_closed(labels, state):
    docker = ComposeDocker(labels)
    manager = Manager(docker)
    worker = next(item for item in manager.status()["services"] if item["id"] == "worker")
    assert worker["state"] == state
    assert worker["actions"] == []
    with pytest.raises(ManagerError, match="docker_error"):
        manager.service_action("worker", "restart")
    with pytest.raises(ManagerError, match="docker_error"):
        manager.logs("worker", 200)
    assert not any(call[0] in ("restart", "logs") for call in docker.calls)


def test_oneoff_remains_in_cleanup_inventory_and_protects_its_image():
    docker = ComposeDocker(({"com.docker.compose.oneoff": "True"},))
    docker.objects[0]["State"].update(Running=False, Status="exited")
    manager = Manager(docker)
    containers, _, _ = manager._inventory()
    assert containers == docker.objects
    images = [
        {
            "Id": "sha256:used",
            "Config": {"Labels": {"aegisflow.install": docker.install_id}},
            "Created": "2026-01-01T00:00:00Z",
        }
    ]
    assert manager._items(containers, images, []) == []


def test_service_and_action_are_allowlisted():
    docker = RecordingDocker()
    with pytest.raises(ManagerError):
        Manager(docker).service_action("database", "stop")
    with pytest.raises(ManagerError):
        Manager(docker).service_action("worker", "exec")
    assert docker.calls == []


def test_certify_rejects_other_cli_before_docker_calls():
    docker = RecordingDocker()
    manager = Manager(docker, certify_image="certify:local")
    with pytest.raises(ManagerError, match="not_supported"):
        manager.certify("claude; touch /tmp/nope")
    assert docker.calls == []


def test_certify_requires_image():
    docker = RecordingDocker()
    with pytest.raises(ManagerError, match="certify_image_missing"):
        Manager(docker).certify("claude")
    assert docker.calls == []


def test_certify_rejects_image_owned_by_another_install():
    class ForeignImageDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                value = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": "other-install"}}}]
                )
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    docker = ForeignImageDocker()
    with pytest.raises(ManagerError, match="certify_image_missing"):
        Manager(docker, "sha256:" + "a" * 64).certify("claude")
    assert not any(call[0] == "run" for call in docker.calls)


def test_certify_runs_from_inspected_worker_configuration_and_removes_container(monkeypatch, tmp_path):
    class CertifyDocker(RecordingDocker):
        def __init__(self):
            super().__init__(("worker123456789",))
            self.install_id = "test-install"

        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                output = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": self.install_id}}}]
                )
            elif args[0] in ("network", "volume", "image") or (
                args[0] == "ps" and any("p-certify-" in value for value in args)
            ):
                output = ""
            elif args[0] == "ps":
                output = "worker123456789"
            elif args[0] == "inspect":
                if args[1] != "worker123456789":
                    return subprocess.CompletedProcess(
                        args,
                        0,
                        json.dumps([{"Id": args[1], "State": {"Running": False, "ExitCode": 0}}]).encode(),
                        b"",
                    )
                worker = {
                    "Id": "worker123456789",
                    "Config": {
                        "Labels": {
                            "aegisflow.install": self.install_id,
                            "com.docker.compose.service": "worker",
                        },
                        "User": "1000:1000",
                        "Env": ["YUCREW_HOME=" + str(tmp_path), "YUCREW_CLAUDE_PATH=/usr/local/bin/claude"],
                    },
                    "HostConfig": {
                        "GroupAdd": ["998"],
                        "Memory": 8,
                        "MemorySwap": 16,
                        "PidsLimit": 64,
                        "NanoCpus": 500_000_000,
                        "ReadonlyRootfs": True,
                        "CapDrop": ["ALL"],
                        "SecurityOpt": ["no-new-privileges:true"],
                        "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=1048576"},
                        "NetworkMode": "host",
                    },
                    "State": {"Running": True},
                }
                output = json.dumps([worker])
            elif args[0] == "run":
                output = "a" * 64
            elif args[0] == "wait":
                output = "0"
            else:
                output = ""
            return subprocess.CompletedProcess(args, 0, output.encode(), b"")

    home = tmp_path
    report_path = home / "data" / "certification" / "claude" / "report.json"
    report_path.parent.mkdir(parents=True)
    report_path.write_text('{"status":"failed","cases":[]}')
    monkeypatch.setenv("YUCREW_HOME", str(home))
    docker = CertifyDocker()
    result = Manager(docker, "sha256:" + "c" * 64).certify("claude")
    run = next(call for call in docker.calls if call[0] == "run")
    assert result == {"exitCode": 0, "report": {"status": "failed", "cases": []}}
    certify_label = next(value for value in run if value.startswith("aegisflow.conformance-install="))
    certify_env = next(value for value in run if value.startswith("YUCREW_CONFORMANCE_INSTALL="))
    assert certify_label.removeprefix("aegisflow.conformance-install=") == certify_env.removeprefix(
        "YUCREW_CONFORMANCE_INSTALL="
    )
    assert certify_label.startswith("aegisflow.conformance-install=p-certify-")
    normalized = list(run)
    for value in (certify_label, certify_env):
        index = normalized.index(value)
        del normalized[index - 1 : index + 1]
    normalized_run = tuple(normalized)
    assert normalized_run == (
        "run",
        "--detach",
        "--name",
        run[3],
        "--label",
        "aegisflow.install=test-install",
        "--label",
        "aegisflow.role=certify",
        "--volumes-from",
        "worker123456789",
        "--network",
        "host",
        "--user",
        "1000:1000",
        "--group-add",
        "998",
        "--memory",
        "8",
        "--memory-swap",
        "16",
        "--pids-limit",
        "64",
        "--cpus",
        "0.5",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=1048576",
        "--env",
        "YUCREW_HOME=" + str(home),
        "--env",
        "YUCREW_CLAUDE_PATH=/usr/local/bin/claude",
        "--volume",
        f"{home}/config:{home}/config:ro",
        "--entrypoint",
        "python",
        "sha256:" + "c" * 64,
        "/opt/aegisflow/deploy/home-admin.py",
        "--certify",
        str(home),
        "claude",
    )
    assert ("rm", "-f", "a" * 64) in docker.calls


def test_certify_timeout_requests_force_removal(monkeypatch, tmp_path):

    class TimeoutDocker:
        install_id = "test-install"

        def __init__(self):
            self.calls = []

        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                value = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": self.install_id}}}]
                )
            elif args[0] in ("network", "volume", "image") or (
                args[0] == "ps" and any("p-certify-" in value for value in args)
            ):
                value = ""
            elif args[0] == "ps":
                value = "worker123456789" if "label=com.docker.compose.service=worker" in args else ""
            elif args[0] == "inspect" and args[1] == "worker123456789":
                value = json.dumps(
                    [
                        {
                            "Id": "worker123456789",
                            "Config": {
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "com.docker.compose.service": "worker",
                                },
                                "User": "1000:1000",
                                "Env": ["YUCREW_HOME=" + str(tmp_path)],
                            },
                            "HostConfig": {"NetworkMode": "host"},
                            "State": {"Running": True},
                        }
                    ]
                )
            elif args[0] == "run":
                value = "a" * 64
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    ticks = iter((0.0, 901.0))
    monkeypatch.setattr("aegisflow.ops.docker.time.monotonic", lambda: next(ticks))
    docker = TimeoutDocker()
    with pytest.raises(ManagerError, match="docker_error"):
        Manager(docker, "certify:local").certify("claude")
    assert ("rm", "-f", "a" * 64) in docker.calls


def test_startup_cleanup_removes_only_owned_certification_containers():
    class CleanupDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[0] == "ps":
                value = "abc123456789"
            elif args[0] == "inspect":
                value = json.dumps(
                    [
                        {
                            "Id": "abc123456789",
                            "Config": {
                                "Env": ["YUCREW_CONFORMANCE_INSTALL=p-certify-012345abcdef"],
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "aegisflow.role": "certify",
                                    "aegisflow.conformance-install": "p-certify-012345abcdef",
                                },
                            },
                        }
                    ]
                )
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    docker = CleanupDocker()
    Manager(docker).cleanup_certifications()
    assert ("rm", "-f", "abc123456789") in docker.calls
    assert "label=aegisflow.install=test-install" in docker.calls[0]
    assert "label=aegisflow.role=certify" in docker.calls[0]
    assert any("label=aegisflow.install=p-certify-012345abcdef" in call for call in docker.calls)
    assert any(call[:3] == ("network", "ls", "-q") for call in docker.calls)
    assert any(call[:3] == ("volume", "ls", "-q") for call in docker.calls)
    assert any(call[:3] == ("image", "ls", "-q") for call in docker.calls)


def test_inner_cleanup_uses_real_listing_options_and_docker_identifiers():
    class StrictDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("volume", "ls") and "--no-trunc" in args:
                raise AssertionError("unsupported volume ls flag")
            if args[:2] == ("ps", "-aq"):
                value = "a" * 64
            elif args[:2] == ("network", "ls"):
                value = "b" * 12
            elif args[:2] == ("volume", "ls"):
                value = "tree-" + "c" * 32
            elif args[:2] == ("image", "ls"):
                value = "sha256:" + "d" * 64
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    docker = StrictDocker(())
    Manager(docker)._cleanup_conformance("p-certify-012345abcdef")
    assert ("rm", "-f", "a" * 64) in docker.calls
    assert ("network", "rm", "b" * 12) in docker.calls
    assert ("volume", "rm", "tree-" + "c" * 32) in docker.calls
    assert ("image", "rm", "-f", "sha256:" + "d" * 64) in docker.calls


def test_cleanup_sweep_failure_does_not_replace_completed_certification(monkeypatch, tmp_path):
    from aegisflow.runtime.docker import DockerError

    class CleanupFailureDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                value = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": self.install_id}}}]
                )
            elif args[0] == "ps" and any("com.docker.compose.service=worker" in value for value in args):
                value = "worker123456789"
            elif args[0] == "inspect" and args[1] == "worker123456789":
                value = json.dumps(
                    [
                        {
                            "Id": args[1],
                            "Config": {
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "com.docker.compose.service": "worker",
                                },
                                "User": "1000:1000",
                                "Env": ["YUCREW_HOME=" + str(tmp_path)],
                            },
                            "HostConfig": {"NetworkMode": "host"},
                            "State": {"Running": True},
                        }
                    ]
                )
            elif args[0] == "run":
                value = "a" * 64
            elif args[0] == "inspect" and args[1] == "a" * 64:
                value = json.dumps([{"Id": args[1], "State": {"Running": False, "ExitCode": 0}}])
            elif args[0] == "image" and args[1] == "ls":
                raise DockerError("docker_failed")
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    report = tmp_path / "data/certification/claude/report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"status":"certified"}')
    monkeypatch.setenv("YUCREW_HOME", str(tmp_path))
    result = Manager(CleanupFailureDocker(()), "sha256:" + "e" * 64).certify("claude")
    assert result == {"exitCode": 0, "report": {"status": "certified"}}


def test_startup_sweep_failure_keeps_outer_certification_container():
    from aegisflow.runtime.docker import DockerError

    class SweepFailureDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("ps", "-aq") and any("p-certify-" in value for value in args):
                raise DockerError("docker_failed")
            elif args[0] == "ps":
                value = "a" * 64
            elif args[0] == "inspect":
                value = json.dumps(
                    [
                        {
                            "Id": "a" * 64,
                            "Config": {
                                "Env": ["YUCREW_CONFORMANCE_INSTALL=p-certify-012345abcdef"],
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "aegisflow.role": "certify",
                                    "aegisflow.conformance-install": "p-certify-012345abcdef",
                                },
                            },
                        }
                    ]
                )
            elif args[0] == "stop":
                value = ""
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    docker = SweepFailureDocker(())
    with pytest.raises(ManagerError, match="docker_error"):
        Manager(docker).cleanup_certifications()
    assert ("stop", "--time", "60", "a" * 64) in docker.calls
    assert not any(call[:2] == ("rm", "-f") for call in docker.calls)


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [(b"Error: No such image: sha256:gone", "certify_image_missing"), (b"permission denied", "docker_error")],
)
def test_certify_distinguishes_missing_image_from_other_docker_errors(stderr, expected):
    class ImageErrorDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 1, b"", stderr)

    with pytest.raises(ManagerError, match=expected):
        Manager(ImageErrorDocker(()), "sha256:" + "a" * 64).certify("claude")


def test_cancel_before_container_id_is_stored_is_observed(monkeypatch, tmp_path):
    manager = None

    class CancelDuringRunDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                value = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": self.install_id}}}]
                )
            elif args[0] == "ps" and any("com.docker.compose.service=worker" in item for item in args):
                value = "worker123456789"
            elif args[0] == "inspect" and args[1] == "worker123456789":
                value = json.dumps(
                    [
                        {
                            "Id": args[1],
                            "Config": {
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "com.docker.compose.service": "worker",
                                },
                                "User": "1000:1000",
                                "Env": ["YUCREW_HOME=" + str(tmp_path)],
                            },
                            "HostConfig": {"NetworkMode": "host"},
                            "State": {"Running": True},
                        }
                    ]
                )
            elif args[0] == "run":
                assert manager is not None
                manager.cancel_certification()
                value = "a" * 64
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    report = tmp_path / "data/certification/claude/report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"status":"certified"}')
    monkeypatch.setenv("YUCREW_HOME", str(tmp_path))
    docker = CancelDuringRunDocker(())
    manager = Manager(docker, "sha256:" + "e" * 64)
    with pytest.raises(ManagerError, match="certification_stopped"):
        manager.certify("claude")
    assert ("rm", "-f", "a" * 64) in docker.calls
    assert not any(call[:2] == ("inspect", "a" * 64) for call in docker.calls)


def test_cancel_with_outer_id_stops_then_sweeps_before_removing_outer(monkeypatch, tmp_path):
    manager = None

    class CancelAfterRunDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("image", "inspect"):
                value = json.dumps(
                    [{"Id": args[2], "Config": {"Labels": {"aegisflow.install": self.install_id}}}]
                )
            elif args[0] == "ps" and any("com.docker.compose.service=worker" in item for item in args):
                value = "worker123456789"
            elif args[0] == "inspect" and args[1] == "worker123456789":
                value = json.dumps(
                    [
                        {
                            "Id": args[1],
                            "Config": {
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "com.docker.compose.service": "worker",
                                },
                                "User": "1000:1000",
                                "Env": ["YUCREW_HOME=" + str(tmp_path)],
                            },
                            "HostConfig": {"NetworkMode": "host"},
                            "State": {"Running": True},
                        }
                    ]
                )
            elif args[0] == "run":
                value = "a" * 64
            elif args[0] == "inspect" and args[1] == "a" * 64:
                assert manager is not None
                manager.cancel_certification()
                value = json.dumps([{"Id": args[1], "State": {"Running": True}}])
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    report = tmp_path / "data/certification/claude/report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"status":"certified"}')
    monkeypatch.setenv("YUCREW_HOME", str(tmp_path))
    monkeypatch.setattr("aegisflow.ops.docker.time.sleep", lambda _: None)
    docker = CancelAfterRunDocker(())
    manager = Manager(docker, "sha256:" + "e" * 64)
    with pytest.raises(ManagerError, match="certification_stopped"):
        manager.certify("claude")
    stop = docker.calls.index(("stop", "--time", "60", "a" * 64))
    inner_listing = next(
        index for index, call in enumerate(docker.calls) if call[:2] == ("volume", "ls") and index > stop
    )
    remove = docker.calls.index(("rm", "-f", "a" * 64))
    assert stop < inner_listing < remove


def test_startup_cleanup_rejects_container_with_changed_role():
    class ChangedRoleDocker(RecordingDocker):
        def run(self, *args, **kwargs):
            self.calls.append(args)
            if args[0] == "ps":
                value = "abc123456789"
            elif args[0] == "inspect":
                value = json.dumps(
                    [
                        {
                            "Id": "abc123456789",
                            "Config": {
                                "Labels": {
                                    "aegisflow.install": self.install_id,
                                    "aegisflow.role": "worker",
                                }
                            },
                        }
                    ]
                )
            else:
                value = ""
            return subprocess.CompletedProcess(args, 0, value.encode(), b"")

    docker = ChangedRoleDocker()
    with pytest.raises(ManagerError, match="docker_error"):
        Manager(docker).cleanup_certifications()
    assert not any(call[0] == "rm" for call in docker.calls)


@pytest.mark.docker
def test_startup_cleanup_removes_real_certification_container(docker, image):
    identifier = (
        docker.run(
            "run",
            "--detach",
            "--network",
            "none",
            *docker.labels(role="certify"),
            image,
            "sleep",
            "30",
        )
        .stdout.decode("ascii")
        .strip()
    )
    assert identifier
    Manager(docker).cleanup_certifications()
    assert docker.owned("container", role="certify") == ()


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
