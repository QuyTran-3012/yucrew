"""Mở từng hộp phụ bằng hàm sản phẩm; giữ hộp sống trong lúc đo."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.entities import Scope
from aegisflow.design.browser import visit
from aegisflow.design.keys import comparison_key
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget
from aegisflow.quality import scan_run
from aegisflow.quality.checks_config import load_checks
from aegisflow.quality.runner import run_checks
from aegisflow.quality.scan_image import ScanTools
from aegisflow.quality.scripts import CheckScript
from aegisflow.runtime.dependencies import IMAGE, install_dependencies, pinned_image
from aegisflow.runtime.network import Allow, NetworkPool
from aegisflow.runtime.preview_relay import PreviewRelay
from aegisflow.runtime.sandbox import Grant, Limits, ensure_image
from aegisflow.runtime.tree import import_tree
from tests.runtime.dependency_fixture import manifests


class Observed(BaseException):
    pass


def cached(docker, role):
    identifiers = (
        docker.run("image", "ls", "-q", "--no-trunc", "--filter", f"label=aegisflow.role={role}")
        .stdout.decode()
        .split()
    )
    assert identifiers, "cached_image_required:" + role
    return identifiers[0]


def exercise(docker, image, case, observe):
    grant = Grant(
        install_id=docker.install_id,
        request_id=uuid4().hex,
        attempt_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=False,
    )
    original = docker.run
    runtime = original("volume", "create", *docker.labels(role="probe-runtime")).stdout.decode().strip()
    # Chỉ gắn Python và thư viện chuẩn, không có dữ liệu hay công cụ điều khiển.
    original(
        "run",
        "--rm",
        *docker.labels(role="probe-runtime-copy"),
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={runtime},dst=/out",
        image,
        "python",
        "-c",
        "import pathlib,shutil; s=pathlib.Path('/usr/local'); o=pathlib.Path('/out'); "
        "(o/'bin').mkdir(exist_ok=True); shutil.copy2(s/'bin/python3.12',o/'bin/python3.12'); "
        "(o/'bin/python3').symlink_to('python3.12'); "
        "shutil.copytree(s/'lib',o/'lib',dirs_exist_ok=True,"
        "ignore=shutil.ignore_patterns('site-packages','node_modules')); "
        "shutil.copy2('/lib/x86_64-linux-gnu/libffi.so.8',o/'lib/libffi.so.8')",
    )
    node = ensure_image(docker, "node.Dockerfile")
    dependency_image = pinned_image(original("image", "inspect", IMAGE).stdout)
    browser = cached(docker, "browser-image")
    scanner = cached(docker, "scan-image")
    source = case.data / "extra-source"
    source.mkdir()
    (source / "app.js").write_text(
        "require('http').createServer((q,s)=>s.end('ok')).listen(process.env.PORT,process.env.HOST)"
    )
    snapshot = import_tree(docker, source, grant)
    config = UiConfig(
        build=("node", "-e", "void 0"),
        start=("node", "app.js"),
        port=8080,
        ready_path="/",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        states={"ready": UiState(ready=UiTarget(test_id="ready"))},
    )
    target, seen = None, set()

    def run(*args, **kwargs):
        if args[0] == "create":
            # Ảnh Node không có Python; thêm mount chỉ đọc cho cùng một probe.
            selected_image = next((value for value in args if value in (node, dependency_image)), None)
            if selected_image:
                index = args.index(selected_image)
                args = (
                    *args[:index],
                    "--mount",
                    f"type=volume,src={runtime},dst=/opt/isolation-python,readonly",
                    *args[index:],
                )
            if target == "browser" and "aegisflow.role=browser" in args:
                # Chờ trước capture để probe không đua với một job quá ngắn.
                index = args.index(browser)
                entry = args.index("--entrypoint")
                command = args[entry + 1]
                args = (
                    *args[: entry + 1],
                    "/bin/sh",
                    *args[entry + 2 : index + 1],
                    "-c",
                    'sleep 1800; exec "$@"',
                    "probe-delay",
                    command,
                    *args[index + 1 :],
                )
        if args[0] == "start" and "-a" in args and target == "browser":
            info = json.loads(original("inspect", args[-1]).stdout)[0]
            if info["Config"]["Labels"].get("aegisflow.role") == "browser":
                args = ("start", args[-1])
        result = original(*args, **kwargs)
        identifier = None
        if args[0] == "start" and "-a" not in args:
            identifier = args[-1]
        elif args[0] == "run" and "aegisflow.role=preview" in args:
            identifier = result.stdout.decode().strip()
        if identifier:
            info = json.loads(original("inspect", identifier).stdout)[0]
            role = info["Config"]["Labels"].get("aegisflow.role")
            if target == "browser" and role == "app-server" and info["HostConfig"]["NetworkMode"] != "none":
                with patch.object(docker, "run", original):
                    observe(info["Id"], "preview-app")
                seen.add("preview-app")
            matches = (
                (target == "checks" and role == "sandbox")
                or (target == "scan" and info["Name"].startswith("/scan-"))
                or (
                    target == "dependencies"
                    and role == "dependencies"
                    and info["HostConfig"]["NetworkMode"] != "none"
                )
                or (role == target and target not in {"checks", "scan", "dependencies"})
            )
            if matches:
                with patch.object(docker, "run", original):
                    observe(info["Id"], target)
                seen.add(target)
                raise Observed()
        return result

    def invoke(role, function):
        nonlocal target
        target = role
        with patch.object(docker, "run", run), pytest.raises(Observed):
            function()
        assert role in seen, "extra_box_not_observed:" + role

    try:
        script = CheckScript(
            id="isolation",
            argv=(
                "python",
                "-c",
                "from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2])",
                "{report}",
                "<testsuite><testcase name='ok'/></testsuite>",
            ),
            timeout_s=30,
            needs=(),
            suite="pytest",
        )
        # Browser dùng đúng image đã dựng từ fixture capture hiện có.
        invoke(
            "browser",
            lambda: visit(
                docker,
                browser,
                config,
                (comparison_key("/", "ready", (400, 300), "en-US", "light", "fixture"),),
                snapshot=snapshot,
                app_image=node,
                limits=Limits(),
                deadline_s=1800,
            ),
        )
        package, lock = manifests()
        (source / "package.json").write_bytes(package)
        (source / "package-lock.json").write_bytes(lock)
        dependencies = import_tree(docker, source, grant)
        try:
            invoke(
                "dependencies",
                lambda: install_dependencies(
                    docker,
                    dependencies,
                    enabled=True,
                    request_id=grant.request_id,
                    registry=Allow(host="registry.test", port=443),
                    pool=NetworkPool(),
                    limits=Limits(),
                    deadline_s=1800,
                ),
            )
        finally:
            original("volume", "rm", dependencies.volume)
        network = "s2-preview-" + uuid4().hex
        NetworkPool().create(docker, network, internal=True, labels={"role": "preview-test"})
        relay_root = case.data / "relay"
        relay_root.mkdir()
        relay = PreviewRelay(docker, network, "upstream", 8080, relay_root, {})
        try:
            invoke("preview", relay.start)
        finally:
            relay.close()
            original("network", "rm", network)
        invoke(
            "checks",
            lambda: run_checks(
                docker,
                SourceTree(case.ctx.root, case.ctx.sha),
                scripts=(script,),
                grant=grant,
                scope=Scope.REQUEST,
                snapshot_id="isolation",
                head_sha=case.ctx.sha,
                stop=lambda: False,
            ),
        )
        # Image quét đã dựng sẵn; không cần cài lại bộ quét trên host để đo cách ly.
        with patch.object(scan_run, "ensure_scan_image", return_value=scanner):
            invoke(
                "scan",
                lambda: scan_run.run_scan(
                    docker,
                    case.ctx.root,
                    tools=ScanTools(Path("unused"), Path("unused"), Path("unused")),
                    checks=load_checks(Path.cwd()),
                    rules_dir=Path("config/scan"),
                    base_sha=case.ctx.sha,
                    head_sha=case.ctx.sha,
                    install_id=docker.install_id,
                    owner=grant.request_id,
                ),
            )
        assert seen == {"checks", "scan", "browser", "dependencies", "preview", "preview-app"}
    finally:
        original("volume", "rm", snapshot.volume)
        original("volume", "rm", runtime)
