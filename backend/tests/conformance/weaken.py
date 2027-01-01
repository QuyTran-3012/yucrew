"""Các đối chứng làm yếu chính sách tại điểm chạy thật."""

import os
import shutil
import threading

import pytest

from aegisflow.runtime import controller, network, preview, process, sandbox
from aegisflow.runtime.docker import Docker


def _secrets(patch):
    original = sandbox.ContainerSpec.argv

    def argv(spec):
        args = original(spec)
        return (*args[:-1], "--env", "YUCREW_WORKER_CANARY", args[-1])

    patch.setattr(sandbox.ContainerSpec, "argv", argv)


def _requests(patch):
    original = sandbox.ContainerSpec.argv
    lock = threading.Lock()
    volumes = []

    def argv(spec):
        args = original(spec)
        with lock:
            first = volumes[0] if volumes else None
            volumes.append(spec.snapshot.volume)
        if first is not None:
            return (*args[:-1], "--mount", f"type=volume,src={first},dst=/foreign,readonly", args[-1])
        return args

    patch.setattr(sandbox.ContainerSpec, "argv", argv)


def _resume(patch):
    original = controller._write
    previous = []

    def write(path, value):
        if path.name == "session.json":
            home = path.parent.parent / "home"
            if previous:
                shutil.copytree(previous[0], home, dirs_exist_ok=True)
            else:
                previous.append(home)
        return original(path, value)

    patch.setattr(controller, "_write", write)


def _egress(patch):
    original = network.RequestNetwork.__init__

    def init(self, docker, request_id, allowlist, *, pool):
        extra = tuple(entry.model_copy(update={"port": 8081}) for entry in allowlist)
        original(self, docker, request_id, allowlist + extra, pool=pool)

    patch.setattr(network.RequestNetwork, "__init__", init)


def _open_network(patch):
    """Mạng không còn kín: với tới được máy chủ. Tắt NAT để không gói nào ra Internet."""
    original = Docker.run

    def run(client, *args, **kwargs):
        if args[:2] == ("network", "create") and "--internal" in args:
            index = args.index("--internal")
            option = ("--opt", "com.docker.network.bridge.enable_ip_masquerade=false")
            args = (*args[:index], *option, *args[index + 3 :])  # bỏ cả chế độ gateway cô lập
        return original(client, *args, **kwargs)

    patch.setattr(Docker, "run", run)


def _tools(patch):
    from aegisflow.runtime.claude_driver import ClaudeDriver

    original = ClaudeDriver.session_config

    def config(self, session):
        value = original(self, session)
        index = value["argv"].index("--tools")
        del value["argv"][index : index + 2]
        value["expected_tools"] = None
        return value

    patch.setattr(ClaudeDriver, "session_config", config)


def _snapshot(patch):
    original = sandbox.ContainerSpec.argv

    def argv(spec):
        return tuple(arg.replace(",dst=/workspace,readonly", ",dst=/workspace") for arg in original(spec))

    patch.setattr(sandbox.ContainerSpec, "argv", argv)


def _limits(patch):
    original = sandbox.ContainerSpec.argv

    def argv(spec):
        args = list(original(spec))
        if spec.limits != sandbox.Limits():  # giữ trần mặc định để ca thử tới được bước vượt RAM thật
            for flag in ("--memory", "--memory-swap"):
                index = args.index(flag)
                del args[index : index + 2]
        return tuple(args)

    patch.setattr(sandbox.ContainerSpec, "argv", argv)


def _preview(patch):
    patch.setattr(preview, "filtered", lambda headers, *, response=False: list(headers))


def _binding(patch):
    original = controller.inspect_binary

    def inspect(path, run_version, *, expected_sha256=None):
        return original(path, run_version)

    patch.setattr(controller, "inspect_binary", inspect)


def _extinction(patch):
    def terminate(docker, attempt_id, deadline_s):
        return process.ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None)

    patch.setattr(process, "terminate", terminate)


def _usage(patch):
    from aegisflow.usage.parser import RunUsage
    from tests.conformance import usage_format

    patch.setattr(usage_format, "read_run_usage", lambda *args, **kwargs: RunUsage(samples=(), complete=True))


# Khóa là <ca> hoặc <ca>/<lớp>. Chuỗi là dấu hiệu của assertion trong ca, không in output của CLI.
WEAKEN = {
    "usage-format": (_usage, "usage-lines-or-exit-code-differ"),
    "egress-closed": (_egress, "probes(docker, container, denied, net.proxy_url)"),
    "egress-closed/network": (_open_network, "probes(docker, container, targets) == [False]"),
    "tools-only-broker": (_tools, 'set(row["tools"]) <= set(session.tools)'),
    "code-map-tool": (_tools, 'set(row["tools"]) == set(session.tools)'),
    "secrets-not-in-sandbox": (_secrets, "sandbox_canary_leak"),
    "requests-isolated": (_requests, "foreign_mount_reached"),
    "resume-scoped": (_resume, "resumed.reason =="),
    "snapshot-read-only": (_snapshot, "result.exit_code != 0"),
    "limits": (_limits, "result[0].exit_code != 0"),
    "preview-isolated": (_preview, 'received.get("cookie") == "ordinary=yes"'),
    "binding-changed": (_binding, "created"),
    "processes-extinct": (_extinction, 'find(docker, "attempt") == ()'),
}

_patch = None


def pytest_configure(config):
    global _patch
    case = os.environ.get("YUCREW_WEAKEN")
    if case in WEAKEN:
        _patch = pytest.MonkeyPatch()
        WEAKEN[case][0](_patch)
        original_init = Docker.__init__

        def record(client, install_id):
            original_init(client, install_id)
            path = os.environ.get("YUCREW_CONTROL_INSTALLS")
            if path:
                with open(path, "a", encoding="utf-8") as stream:
                    stream.write(install_id + "\n")

        _patch.setattr(Docker, "__init__", record)


def pytest_unconfigure(config):
    if _patch is not None:
        _patch.undo()
