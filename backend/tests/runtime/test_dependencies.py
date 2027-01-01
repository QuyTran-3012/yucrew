import json
import runpy
from pathlib import Path

import pytest

from aegisflow.runtime.dependencies import (
    IMAGE,
    DependenciesRejected,
    install_dependencies,
    node_image_ref,
    read_lock,
)
from aegisflow.settings import Settings

_fixture = runpy.run_path(str(Path(__file__).with_name("dependency_fixture.py")))
dependency_lab = _fixture["dependency_lab"]
manifests = _fixture["manifests"]
checkout = _fixture["checkout"]
install = _fixture["install"]
request_count = _fixture["request_count"]


def test_settings_dependencies_default_and_env():
    env = {"YUCREW_DATABASE_URL": "postgresql://local/test", "YUCREW_DATA_DIR": "/tmp/test"}
    assert Settings.from_env(env).dependencies == "off"
    assert Settings.from_env(env | {"YUCREW_DEPENDENCIES": "on"}).dependencies == "on"
    with pytest.raises(ValueError):
        Settings.from_env(env | {"YUCREW_DEPENDENCIES": "yes"})


@pytest.mark.parametrize("version", (2, 3))
def test_lock_key_binds_both_files_and_version(version):
    package, lock = manifests()
    document = json.loads(lock)
    document["lockfileVersion"] = version
    lock = json.dumps(document).encode()
    key = read_lock(package, lock, "registry.test")
    assert len(key) == 64
    assert key != read_lock(package + b" ", lock, "registry.test")
    assert key != read_lock(package, lock + b" ", "registry.test")
    assert key == read_lock(package, lock, "registry.test")


@pytest.mark.parametrize(
    "change",
    [
        {"integrity": None},
        {"integrity": "sha256-abc"},
        {"integrity": "sha512-bad"},
        {"resolved": "https://elsewhere.test/a"},
        {"resolved": "http://registry.test/a"},
        {"resolved": "https://registry.test@elsewhere.test/a"},
        {"resolved": "file:../a"},
        {"resolved": "git+https://registry.test/a"},
        {"link": True},
        {"version": "workspace:*"},
    ],
)
def test_lock_rejects_unsupported_entries(change):
    with pytest.raises(DependenciesRejected, match="^lockfile_unsupported$"):
        package, lock = manifests(**change)
        read_lock(package, lock, "registry.test")


@pytest.mark.parametrize(
    "lock", [b"", b"{}", b"null", b"{", b'{"lockfileVersion":1}', manifests()[1] + b" " * (5 * 1024**2)]
)
def test_lock_rejects_missing_invalid_and_large(lock):
    with pytest.raises(DependenciesRejected, match="^lockfile_(missing|unsupported)$"):
        read_lock(manifests()[0], lock, "registry.test")


def test_lock_rejects_large_package():
    with pytest.raises(DependenciesRejected, match="^lockfile_unsupported$"):
        read_lock(manifests()[0] + b" " * (5 * 1024**2), manifests()[1], "registry.test")


def _with_bundled(parent_name, **parent):
    package, raw = manifests()
    lock = json.loads(raw)
    name, entry = next((n, e) for n, e in lock["packages"].items() if n)
    lock["packages"][name] = entry | parent
    child = (name if parent_name is None else parent_name) + "/node_modules/inner"
    lock["packages"][child] = {"version": "1.0.0", "inBundle": True}
    return package, json.dumps(lock).encode()


def test_bundled_package_is_covered_by_its_parent():
    read_lock(*_with_bundled(None, bundleDependencies=["inner"]), "registry.test")


@pytest.mark.parametrize(
    ("parent_name", "parent"),
    [(None, {}), ("node_modules/absent", {"bundleDependencies": ["inner"]})],
)
def test_bundled_package_without_a_bundling_parent_is_refused(parent_name, parent):
    with pytest.raises(DependenciesRejected, match="^lockfile_unsupported$"):
        read_lock(*_with_bundled(parent_name, **parent), "registry.test")


def test_real_install_require_scripts_npmrc_and_reuse(dependency_lab):
    from aegisflow.runtime.dependencies import IMAGE, dependency_mount

    docker, _, _, _, server = dependency_lab
    _, _, call = install(dependency_lab)
    result = call()
    assert result is not None
    output = docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        *docker.labels(role="probe"),
        "--network",
        "none",
        "--read-only",
        "--user",
        "10001:10001",
        "--mount",
        dependency_mount(result),
        IMAGE,
        "node",
        "-e",
        "const f=require('fs');if(require('/workspace/node_modules/tiny')!==42||"
        "f.existsSync('/workspace/node_modules/script-ran'))process.exit(1);"
        "try{f.writeFileSync('/workspace/node_modules/new','bad');process.exit(2)}"
        "catch(e){if(e.code!=='EROFS')throw e}",
    )
    assert output.returncode == 0
    before = request_count(docker, server)
    assert before > 0
    assert call() == result
    assert request_count(docker, server) == before


def test_wrong_integrity_and_deadline_leave_no_install_volume(dependency_lab):
    docker = dependency_lab[0]
    _, _, call = install(dependency_lab, wrong=True)
    with pytest.raises(DependenciesRejected, match="^dependencies_failed$"):
        call()
    assert docker.owned("volume", role="dependencies") == ()
    assert docker.owned("network", request="fixture") == ()
    _, _, call = install(dependency_lab, deadline=0.001)
    with pytest.raises(DependenciesRejected, match="^dependencies_failed$"):
        call()
    assert docker.owned("volume", role="dependencies") == ()


def test_disabled_packages_and_empty_checkout(dependency_lab):
    docker = dependency_lab[0]
    snapshot, args, call = install(dependency_lab, enabled=False)
    with pytest.raises(DependenciesRejected, match="^dependencies_disabled$"):
        call()
    empty = checkout(docker, b"{}", b" " * (5 * 1024**2 + 1))
    assert install_dependencies(docker, empty, **args) is None
    docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        *docker.labels(role="fixture"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={snapshot.volume},dst=/workspace",
        "node:22-slim",
        "rm",
        "/workspace/package.json",
    )
    assert call() is None


def test_unfinished_volume_and_two_callers(dependency_lab):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from aegisflow.runtime.dependencies import IMAGE

    docker, _, _, _, server = dependency_lab
    _, _, call = install(dependency_lab, deadline=90)
    first = call()
    assert first is not None
    docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        *docker.labels(role="fixture"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={first.volume},dst=/deps",
        IMAGE,
        "rm",
        "/deps/.aegisflow-ready",
    )
    barrier = threading.Barrier(2, timeout=10)

    def concurrent_call():
        barrier.wait()
        return call()

    before = request_count(docker, server)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = tuple(executor.submit(concurrent_call) for _ in range(2))
        results = tuple(f.result(timeout=120) for f in futures)
    assert results[0] == results[1]
    assert results[0].volume != first.volume
    assert docker.owned("volume", role="dependencies") == (results[0].volume,)
    assert request_count(docker, server) == before * 2


@pytest.mark.parametrize("where", ["package", "root", "name"])
def test_workspace_entries_are_rejected(where):
    package, lock = map(json.loads, manifests())
    if where == "package":
        package["workspaces"] = ["packages/*"]
    elif where == "root":
        lock["packages"][""]["workspaces"] = ["packages/*"]
    else:
        lock["packages"]["packages/local"] = lock["packages"].pop("node_modules/tiny")
    with pytest.raises(DependenciesRejected, match="^lockfile_unsupported$"):
        read_lock(json.dumps(package).encode(), json.dumps(lock).encode(), "registry.test")


def test_result_limit_before_ready(dependency_lab, monkeypatch):
    import aegisflow.runtime.dependencies as dependencies

    docker = dependency_lab[0]
    assert dependencies.MAX_RESULT == 2 * 1024**3
    monkeypatch.setattr(dependencies, "MAX_RESULT", 10)
    _, _, call = install(dependency_lab)
    with pytest.raises(DependenciesRejected, match="^dependencies_too_large$"):
        call()
    assert docker.owned("volume", role="dependencies") == ()


def test_node_image_comes_from_the_node_dockerfile():
    assert IMAGE == node_image_ref()


def test_pinned_image_is_checked_by_its_repository_digest():
    from aegisflow.runtime.dependencies import IMAGE, DependenciesRejected, pinned_image

    digest = IMAGE.split("@", 1)[1]
    # Kho overlay2 cũ: Id là digest của config, khác digest đã ghim.
    older = {"Id": "sha256:" + "c" * 64, "RepoDigests": ["node@" + digest]}
    assert pinned_image(json.dumps([older]).encode()) == older["Id"]
    for digests in ([], None, ["node@sha256:" + "d" * 64], ["other/node@" + digest]):
        with pytest.raises(DependenciesRejected):
            pinned_image(json.dumps([{"Id": digest, "RepoDigests": digests}]).encode())


def test_proxy_refuses_other_host(dependency_lab):
    from aegisflow.runtime.network import Allow, NetworkPool, RequestNetwork
    from aegisflow.runtime.sandbox import ensure_image

    docker, address, _, _, _ = dependency_lab
    net = RequestNetwork(
        docker,
        "proxy-denial",
        (Allow(host=address, port=443, allow_private=True),),
        pool=NetworkPool("10.220.0.0/16"),
    ).start()
    try:
        script = """import http.client,sys
from urllib.parse import urlsplit
p=urlsplit(sys.argv[1]); c=http.client.HTTPConnection(p.hostname,p.port,timeout=2)
c.set_tunnel(sys.argv[2],443)
try: c.connect()
except OSError as e:
 if '403' in str(e): raise SystemExit(0)
 raise SystemExit(2)
raise SystemExit(1)
"""
        result = docker.run(
            "run",
            "--pull",
            "never",
            "--rm",
            *docker.labels(role="fixture"),
            "--network",
            net.internal,
            ensure_image(docker),
            "python",
            "-c",
            script,
            net.proxy_url,
            "unapproved.invalid",
            check=False,
        )
        assert result.returncode == 0
        assert any(not decision.allowed for decision in net.decisions())
    finally:
        net.close()


@pytest.mark.parametrize("kind", ["container", "volume"])
def test_uncertain_creation_reconciles_owned_resources(dependency_lab, monkeypatch, kind):
    from aegisflow.runtime.docker import DockerError

    docker = dependency_lab[0]
    _, _, call = install(dependency_lab)
    original = docker.run
    failed = False

    def uncertain(*args, **kwargs):
        nonlocal failed
        result = original(*args, **kwargs)
        match = args[0] == "create" if kind == "container" else args[:2] == ("volume", "create")
        if match and not failed:
            failed = True
            raise DockerError("docker_timeout")
        return result

    monkeypatch.setattr(docker, "run", uncertain)
    with pytest.raises(DependenciesRejected, match="^dependencies_failed$"):
        call()
    assert failed
    assert docker.owned("container", role="dependencies") == ()
    assert docker.owned("volume", role="dependencies") == ()


def test_deadline_during_download_cleans_resources(dependency_lab):
    from aegisflow.runtime.dependencies import install_dependencies

    docker, _, _, _, server = dependency_lab
    snapshot, args, _ = install(dependency_lab, deadline=8)
    docker.run("exec", server, "touch", "/tmp/block")
    with pytest.raises(DependenciesRejected, match="^dependencies_failed$"):
        install_dependencies(docker, snapshot, **args)
    assert request_count(docker, server) > 0
    assert docker.owned("container", role="dependencies") == ()
    assert docker.owned("volume", role="dependencies") == ()


def test_key_binds_image_and_format(monkeypatch):
    import aegisflow.runtime.dependencies as dependencies

    package, lock = manifests()
    key = read_lock(package, lock, "registry.test")
    monkeypatch.setattr(dependencies, "IMAGE", "node@sha256:" + "1" * 64)
    assert read_lock(package, lock, "registry.test") != key
    monkeypatch.undo()
    monkeypatch.setattr(dependencies, "FORMAT", b"new-format")
    assert read_lock(package, lock, "registry.test") != key


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo"])
def test_checkout_manifests_must_be_regular_files(dependency_lab, kind):
    from aegisflow.runtime.dependencies import IMAGE

    docker = dependency_lab[0]
    snapshot, _, call = install(dependency_lab)
    scripts = {
        "symlink": "require('fs').symlinkSync('/tmp/other','/workspace/package.json')",
        "directory": "require('fs').mkdirSync('/workspace/package.json')",
        "fifo": "require('child_process').execFileSync('mkfifo',['/workspace/package.json'])",
    }
    docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        *docker.labels(role="fixture"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={snapshot.volume},dst=/workspace",
        IMAGE,
        "node",
        "-e",
        "require('fs').unlinkSync('/workspace/package.json');" + scripts[kind],
    )
    with pytest.raises(DependenciesRejected, match="^dependencies_failed$"):
        call()
    assert docker.owned("volume", role="dependencies") == ()
