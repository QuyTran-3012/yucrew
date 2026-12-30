"""Cài thư viện đã khóa trong container riêng, xuất volume chỉ đọc."""

import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.runtime.docker import Docker, DockerError, stream
from aegisflow.runtime.network import HARDENING, Allow, NetworkPool, RequestNetwork
from aegisflow.runtime.sandbox import Limits, Name, Snapshot, ensure_image

MAX_FILE = 5 * 1024**2
MAX_RESULT = 2 * 1024**3


def node_image_ref() -> str:
    """Đọc image Node duy nhất từ Dockerfile."""
    dockerfile = Path(__file__).resolve().parents[3] / "deploy/runtime/node.Dockerfile"
    match = re.search(r"^FROM\s+(\S+)", dockerfile.read_text(encoding="utf-8"), re.MULTILINE)
    if match is None:
        raise RuntimeError("node_image_invalid")
    return match.group(1)


IMAGE = node_image_ref()
FORMAT = b"aegisflow-dependencies-v1\0"
NPM_REGISTRY = Allow(host="registry.npmjs.org", port=443)


class DependenciesRejected(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Dependencies(Contract):
    volume: Name
    key: Sha256


def pinned_image(inspected: bytes) -> str:
    """Mã image trên máy này, sau khi đối chiếu digest đã ghim.

    `Id` chỉ trùng digest với kho containerd; kho overlay2 cũ ghi digest của config.
    """
    found = json.loads(inspected)[0]
    if "node@" + IMAGE.split("@", 1)[1] not in (found.get("RepoDigests") or ()):
        raise DependenciesRejected("dependencies_failed")
    return found["Id"]


def dependency_mount(dependencies: Dependencies) -> str:
    return f"type=volume,src={dependencies.volume},dst=/workspace/node_modules,readonly"


def read_lock(package_json: bytes, lock: bytes, registry_host: str) -> str:
    if not lock:
        raise DependenciesRejected("lockfile_missing")
    try:
        if max(len(package_json), len(lock)) > MAX_FILE:
            raise ValueError
        package, document = json.loads(package_json), json.loads(lock)
        if not isinstance(package, dict) or document["lockfileVersion"] not in (2, 3):
            raise ValueError
        if package.get("workspaces") or document.get("packages", {}).get("", {}).get("workspaces"):
            raise ValueError
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            if any(
                str(v).startswith(("file:", "git", "workspace:", "link:"))
                for v in package.get(group, {}).values()
            ):
                raise ValueError
        entries = document["packages"]
        if not isinstance(entries, dict):
            raise ValueError

        def check(entry):
            if not isinstance(entry, dict):
                raise ValueError
            if entry.get("link") or any(
                str(entry.get(field, "")).startswith(("file:", "git", "workspace:", "link:"))
                for field in ("version", "resolved")
            ):
                raise ValueError
            url = urlsplit(entry["resolved"])
            if (
                url.scheme != "https"
                or url.netloc != registry_host
                or not url.path.startswith("/")
                or url.username
                or url.password
                or url.fragment
            ):
                raise ValueError
            integrity = entry["integrity"]
            if (
                not integrity.startswith("sha512-")
                or len(base64.b64decode(integrity[7:], validate=True)) != 64
            ):
                raise ValueError
            for child in entry.get("dependencies", {}).values():
                if isinstance(child, dict):
                    check(child)

        def bundled(name, entry):
            # Gói đóng sẵn nằm trong tarball của gói cha, đã được mã băm của gói cha bao trùm.
            if not isinstance(entry, dict) or entry.get("inBundle") is not True or "resolved" in entry:
                return False
            parent = name.rpartition("/node_modules/")[0]
            while parent:
                owner = entries.get(parent)
                if isinstance(owner, dict) and "resolved" in owner:
                    return bool(owner.get("bundleDependencies"))
                parent = parent.rpartition("/node_modules/")[0]
            return False

        for name, entry in entries.items():
            if name:
                if not name.startswith("node_modules/") or ".." in name.split("/"):
                    raise ValueError
                if entry.get("link") or not bundled(name, entry):
                    check(entry)
        for entry in document.get("dependencies", {}).values():
            check(entry)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, binascii.Error):
        raise DependenciesRejected("lockfile_unsupported") from None
    digest = hashlib.sha256(FORMAT + IMAGE.encode())
    for content in (package_json, lock):
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


_READ = """import os,stat,json,base64
result=[]
groups=('dependencies','devDependencies','optionalDependencies')
for name in ('package.json','package-lock.json'):
 try:
  fd=os.open('/checkout/'+name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
 except FileNotFoundError:
  result.extend((None,None) if name=='package.json' else (None,)); break
 with os.fdopen(fd,'rb') as f:
  if not stat.S_ISREG(os.fstat(f.fileno()).st_mode): raise SystemExit(1)
  data=f.read(5242881)
  if len(data)>5242880: raise SystemExit(1)
  result.append(base64.b64encode(data).decode())
  if name=='package.json' and not any(json.loads(data).get(k) for k in groups):
   result.append(None); break
print(json.dumps(result))
"""
_INSTALL = """const fs=require('fs'),cp=require('child_process');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
for(const [name,value] of Object.entries(input.files)) fs.writeFileSync('/work/'+name,value);
const r=cp.spawnSync('npm',['ci','--ignore-scripts','--no-audit','--no-fund',
 '--logs-max=0','--loglevel=silent','--registry='+input.registry,'--proxy='+input.proxy,'--https-proxy='+input.proxy],
 {cwd:'/work',stdio:'ignore',env:{PATH:process.env.PATH,HOME:'/tmp',
 npm_config_cache:'/cache',npm_config_userconfig:'/tmp/user-npmrc',npm_config_globalconfig:'/tmp/global-npmrc',
 ...(input.files['ca.pem']?{NODE_EXTRA_CA_CERTS:'/work/ca.pem'}:{})}});
if(r.status!==0) process.exit(1);
let size=0;
function scan(p){for(const e of fs.readdirSync(p,{withFileTypes:true})){
 const f=p+'/'+e.name,s=fs.lstatSync(f); size+=s.size;
 if(size>input.limit) process.exit(42);
 if(e.isDirectory()) scan(f);
}}
scan('/work/node_modules');
fs.writeFileSync('/work/node_modules/.aegisflow-ready',input.key,{flag:'wx'});
"""


def install_dependencies(
    docker: Docker,
    snapshot: Snapshot,
    *,
    enabled: bool,
    request_id: str,
    registry: Allow,
    pool: NetworkPool,
    limits: Limits,
    deadline_s: float,
    extra_ca: bytes | None = None,
    fresh: bool = False,
) -> Dependencies | None:
    end = time.monotonic() + deadline_s
    operation = uuid4().hex
    network = None
    volume = None
    success = False
    guard = None

    def run(*args: str, stdin: bytes | None = None, check: bool = True):
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise DependenciesRejected("dependencies_failed")
        return docker.run(*args, stdin=stdin, timeout=min(remaining, 30), check=check)

    def create(image: str, *args: str) -> str:
        name = "dependencies-" + uuid4().hex
        flags = ("create", "--pull", "never", "--name", name)
        flags += (
            *docker.labels(role="dependencies", request=request_id, operation=operation),
            *HARDENING,
            *args,
            image,
            "sleep",
            "infinity",
        )
        identifier = run(*flags).stdout.decode().strip()
        run("start", identifier)
        return identifier

    try:
        if snapshot.volume not in docker.owned("volume"):
            raise DependenciesRejected("dependencies_failed")
        reader = create(
            ensure_image(docker),
            "--network",
            "none",
            "--user",
            "10001:10001",
            "--mount",
            f"type=volume,src={snapshot.volume},dst=/checkout,readonly",
        )
        with stream(
            ("exec", reader, "python", "-I", "-c", _READ),
            stdout=True,
            timeout=max(0.001, end - time.monotonic()),
        ) as pipe:
            assert pipe is not None
            raw = pipe.read(14 * 1024**2)
        values = json.loads(raw)
        package, lock = tuple(base64.b64decode(v) if v is not None else None for v in values)
        if package is None:
            return None
        manifest = json.loads(package)
        if not any(manifest.get(k) for k in ("dependencies", "devDependencies", "optionalDependencies")):
            return None
        if not enabled:
            raise DependenciesRejected("dependencies_disabled")
        host = registry.host + (f":{registry.port}" if registry.port != 443 else "")
        key = read_lock(package, lock or b"", host)
        if fresh:
            # Khóa riêng: không đọc, xóa hay công bố lại cache chung.
            key = hashlib.sha256(f"{key}:{operation}".encode()).hexdigest()
        image = pinned_image(run("image", "inspect", IMAGE).stdout)
        lock_dir = Path(tempfile.gettempdir()) / "aegisflow-dependencies"
        lock_dir.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(
            lock_dir / f"{docker.install_id}-{key}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        guard = os.fdopen(fd, "w")
        while True:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise DependenciesRejected("dependencies_failed") from None
                time.sleep(0.02)
        for candidate in () if fresh else docker.owned("volume", role="dependencies", key=key):
            probe = create(
                image,
                "--network",
                "none",
                "--user",
                "10001:10001",
                "--mount",
                f"type=volume,src={candidate},dst=/deps,readonly",
            )
            result = run(
                "exec",
                probe,
                "node",
                "-e",
                "process.exit(require('fs').readFileSync('/deps/.aegisflow-ready','utf8')===process.argv[1]?0:1)",
                key,
                check=False,
            )
            run("rm", "-f", probe)
            if result.returncode == 0:
                return Dependencies(volume=candidate, key=key)
            run("volume", "rm", candidate)
        volume = "dependencies-" + uuid4().hex
        run("volume", "create", *docker.labels(role="dependencies", key=key), volume)
        mount = f"type=volume,src={volume},dst=/work/node_modules"
        init = create(image, "--network", "none", "--user", "0:0", "--mount", mount)
        run("exec", init, "chmod", "0777", "/work/node_modules")
        run("rm", "-f", init)
        network = RequestNetwork(docker, request_id, (registry,), pool=pool).start()
        installer = create(
            image,
            "--network",
            network.internal,
            "--user",
            "10001:10001",
            "--cpus",
            str(limits.cpus),
            "--memory",
            str(limits.memory_bytes),
            "--memory-swap",
            str(limits.memory_bytes),
            "--pids-limit",
            str(limits.pids),
            "--ulimit",
            f"fsize={limits.disk_bytes}:{limits.disk_bytes}",
            "--tmpfs",
            "/work:rw,nosuid,nodev,size=16777216,uid=10001,gid=10001",
            "--tmpfs",
            f"/cache:rw,nosuid,nodev,size={min(limits.disk_bytes, 2 * 1024**3)},uid=10001,gid=10001",
            "--mount",
            mount,
        )
        files = {"package.json": package.decode(), "package-lock.json": (lock or b"").decode()}
        if extra_ca is not None:
            files["ca.pem"] = extra_ca.decode("ascii")
        payload = json.dumps(
            dict(files=files, registry=f"https://{host}/", proxy=network.proxy_url, key=key, limit=MAX_RESULT)
        ).encode()
        result = docker.run(
            "exec",
            "-i",
            installer,
            "node",
            "-e",
            _INSTALL,
            stdin=payload,
            timeout=max(0.001, end - time.monotonic()),
            check=False,
        )
        if result.returncode:
            raise DependenciesRejected(
                "dependencies_too_large" if result.returncode == 42 else "dependencies_failed"
            )
        success = True
        return Dependencies(volume=volume, key=key)
    except DependenciesRejected:
        raise
    except (DockerError, OSError, ValueError, TypeError, AttributeError):
        raise DependenciesRejected("dependencies_failed") from None
    finally:
        try:
            failed = False
            for _ in range(2):
                failed = False
                try:
                    for identifier in docker.owned("container", role="dependencies", operation=operation):
                        docker.run("rm", "-f", identifier)
                except DockerError:
                    failed = True
                try:
                    if (
                        volume is not None
                        and not success
                        and volume in docker.owned("volume", role="dependencies")
                    ):
                        docker.run("volume", "rm", volume)
                except DockerError:
                    failed = True
                try:
                    if network is not None:
                        network.close()
                except DockerError:
                    failed = True
                if not failed:
                    break
            if failed:
                if volume is not None and volume in docker.owned("volume", role="dependencies"):
                    docker.run("volume", "rm", volume)
                raise DependenciesRejected("dependencies_failed")
        except DockerError:
            raise DependenciesRejected("dependencies_failed") from None
        finally:
            if guard is not None:
                guard.close()
