"""Registry TLS giả; chỉ phục vụ tarball tạo ngay trong test."""

import base64
import hashlib
import io
import json
import subprocess
import tarfile
import time
from typing import Any
from uuid import uuid4

import pytest

from aegisflow.runtime.docker import Docker
from aegisflow.runtime.network import HARDENING, NetworkPool
from aegisflow.runtime.sandbox import ensure_image

SERVER = """import sys,json,ssl,base64,http.server,time,os
v=json.load(open('/tmp/input.json'))
for name in ('cert','key'):
 open('/tmp/'+name,'w').write(v[name])
data=base64.b64decode(v['tar'])
class Handler(http.server.BaseHTTPRequestHandler):
 def do_GET(self):
  with open('/tmp/requests','ab') as f: f.write(b'x')
  if os.path.exists('/tmp/block'): time.sleep(30)
  self.send_response(200); self.send_header('Content-Length',str(len(data)))
  self.end_headers(); self.wfile.write(data)
 def log_message(self,*args): pass
s=http.server.HTTPServer(('0.0.0.0',443),Handler)
c=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain('/tmp/cert','/tmp/key')
s.socket=c.wrap_socket(s.socket,server_side=True)
open('/tmp/ready','w').close()
s.serve_forever()
"""


class RegistryDocker(Docker):
    server: str | None = None
    attached: set[str]

    def run(self, *args, **kwargs):
        matching = (
            next((n for n in self.attached if n.startswith(args[2])), None)
            if args[:2] == ("network", "rm")
            else None
        )
        if matching is not None:
            assert self.server is not None
            super().run("network", "disconnect", args[2], self.server, check=False)
            self.attached.remove(matching)
        return super().run(*args, **kwargs)


@pytest.fixture
def dependency_lab(tmp_path):
    docker = RegistryDocker("dependencies-test-" + uuid4().hex)
    docker.attached = set()
    image = ensure_image(docker)
    try:
        net = NetworkPool("10.219.0.0/16").create(
            docker, "registry-" + uuid4().hex, internal=True, labels={"role": "fixture"}
        )
        box = (
            docker.run(
                "run",
                "--pull",
                "never",
                "-d",
                *docker.labels(role="fixture"),
                "--network",
                net,
                *HARDENING,
                "--user",
                "0:0",
                image,
                "sleep",
                "infinity",
            )
            .stdout.decode()
            .strip()
        )
        address = "registry-" + uuid4().hex
        cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
        subprocess.run(
            (
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "1",
                "-subj",
                "/CN=fixture",
                "-addext",
                "subjectAltName=DNS:" + address,
            ),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            files = {
                "package/package.json": json.dumps(
                    {
                        "name": "tiny",
                        "version": "1.0.0",
                        "main": "index.js",
                        "scripts": {"install": "touch /work/node_modules/script-ran"},
                    }
                ).encode(),
                "package/index.js": b"module.exports=42;",
            }
            for name, content in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
        tarball = archive.getvalue()
        payload = json.dumps(
            dict(cert=cert.read_text(), key=key.read_text(), tar=base64.b64encode(tarball).decode())
        ).encode()
        docker.run(
            "exec",
            "-i",
            box,
            "python",
            "-c",
            "import sys;open('/tmp/input.json','wb').write(sys.stdin.buffer.read())",
            stdin=payload,
        )
        docker.run("exec", "-d", box, "python", "-u", "-c", SERVER)
        docker.server = box
        end = time.monotonic() + 5
        while docker.run("exec", box, "test", "-f", "/tmp/ready", check=False).returncode:
            assert time.monotonic() < end
            time.sleep(0.02)
        yield docker, address, cert.read_bytes(), tarball, box
    finally:
        for kind, command in (
            ("container", ("rm", "-f")),
            ("network", ("network", "rm")),
            ("volume", ("volume", "rm")),
        ):
            for identifier in docker.owned(kind):
                docker.run(*command, identifier)
            assert docker.owned(kind) == ()


def manifests(**changes):
    package = {"name": "fixture", "version": "1.0.0", "dependencies": {"tiny": "1.0.0"}}
    entry = {
        "version": "1.0.0",
        "resolved": "https://registry.test/tiny.tgz",
        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(b"fixture").digest()).decode(),
    }
    entry.update(changes)
    lock = {"lockfileVersion": 3, "packages": {"": package, "node_modules/tiny": entry}}
    return json.dumps(package).encode(), json.dumps(lock).encode()


def checkout(docker, package, lock, *, npmrc=True):
    from aegisflow.runtime.sandbox import Snapshot, ensure_image

    volume = docker.run("volume", "create", *docker.labels(role="snapshot")).stdout.decode().strip()
    script = """import sys,json,base64
for name,data in json.loads(sys.stdin.buffer.read()).items():
 open('/workspace/'+name,'wb').write(base64.b64decode(data))
"""
    files = {"package.json": package, "package-lock.json": lock}
    if npmrc:
        files[".npmrc"] = b"registry=https://unapproved.invalid/\nignore-scripts=false\n"
    docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        "-i",
        *docker.labels(role="fixture"),
        "--network",
        "none",
        "--user",
        "0:0",
        "--mount",
        f"type=volume,src={volume},dst=/workspace",
        ensure_image(docker),
        "python",
        "-c",
        script,
        stdin=json.dumps({k: base64.b64encode(v).decode() for k, v in files.items()}).encode(),
    )
    return Snapshot(volume=volume, tree_digest="a" * 64)


def install(lab, *, wrong=False, enabled=True, deadline=30):
    from aegisflow.runtime.dependencies import install_dependencies
    from aegisflow.runtime.network import Allow, NetworkPool
    from aegisflow.runtime.sandbox import Limits

    docker, address, ca, tarball, server = lab

    class RegistryPool(NetworkPool):
        def create(self, docker, name, *, internal, labels):
            network = super().create(docker, name, internal=True, labels=labels)
            if not internal:
                docker.run("network", "connect", "--alias", address, network, server)
                assert isinstance(docker, RegistryDocker)
                docker.attached.add(network)
            return network

    package, raw = manifests()
    lock = json.loads(raw)
    entry = lock["packages"]["node_modules/tiny"]
    entry["resolved"] = f"https://{address}/tiny.tgz"
    entry["integrity"] = (
        "sha512-" + base64.b64encode(hashlib.sha512(b"wrong" if wrong else tarball).digest()).decode()
    )
    snapshot = checkout(docker, package, json.dumps(lock).encode())
    args: dict[str, Any] = dict(
        enabled=enabled,
        request_id="fixture",
        registry=Allow(host=address, port=443, allow_private=True),
        pool=RegistryPool("10.220.0.0/16"),
        limits=Limits(),
        deadline_s=deadline,
        extra_ca=ca,
    )
    return snapshot, args, lambda: install_dependencies(docker, snapshot, **args)


def request_count(docker, server):
    return int(
        docker.run(
            "exec",
            server,
            "python",
            "-c",
            "from pathlib import Path;p=Path('/tmp/requests');print(p.stat().st_size if p.exists() else 0)",
        ).stdout
    )
