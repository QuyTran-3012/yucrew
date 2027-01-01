"""Dựng cả bộ Compose thật với tên và cổng riêng, chạy giả lập, rồi gỡ sạch."""

import http.client
import json
import os
import secrets
import socket
import ssl
import subprocess
import tempfile
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
FILE = ROOT / "deploy/compose.home.yaml"
HOST = "console.yucrew.localhost"
SERVICES = {"db", "migrate", "api", "web", "proxy", "worker", "timer", "ops", "preview"}


def test_compose_service_inventory():
    assert set(yaml.safe_load(FILE.read_text())["services"]) == SERVICES


def docker(*args, timeout=120, check=True):
    result = subprocess.run(("docker", *args), capture_output=True, text=True, timeout=timeout)
    assert not check or result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def free_ports(count):
    held = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    try:
        return [item.getsockname()[1] for item in held]
    finally:
        for item in held:
            item.close()


class Home:
    def __init__(self, root):
        self.name = "home-" + uuid4().hex[:12]
        self.root = root
        for name in ("data", "backups", "caddy", "postgres", "secrets"):
            (root / name).mkdir(mode=0o700)
        self.password = secrets.token_hex(24)
        db, api, web, console, preview, preview_https = free_ports(6)
        self.console = console
        self.secret("db-password", self.password)
        self.secret(
            "database-url", f"postgresql+psycopg://aegisflow:{self.password}@127.0.0.1:{db}/aegisflow"
        )
        self.key = secrets.token_hex(32)
        self.secret("key", self.key)
        values = {
            "YUCREW_HOME": root,
            "YUCREW_INSTALL": self.name,
            "YUCREW_BACKEND_IMAGE": "aegisflow-backend:" + self.name,
            "YUCREW_WEB_IMAGE": "aegisflow-web:" + self.name,
            "YUCREW_CERTIFY_IMAGE": "unavailable",
            "YUCREW_UID": os.getuid(),
            "YUCREW_GID": os.getgid(),
            "YUCREW_DOCKER_GID": Path("/var/run/docker.sock").stat().st_gid,
            "YUCREW_DB_PORT": db,
            "YUCREW_API_PORT": api,
            "YUCREW_WEB_PORT": web,
            "YUCREW_CONSOLE_PORT": console,
            "YUCREW_PREVIEW_PORT": preview,
            "YUCREW_PREVIEW_HTTPS_PORT": preview_https,
        }
        self.vars = root / "compose-vars"
        self.vars.write_text("".join(f"{key}={value}\n" for key, value in values.items()))

    def secret(self, name, value):
        path = self.root / "secrets" / name
        path.write_text(value + "\n")
        path.chmod(0o600)

    def compose(self, *args, timeout=300, check=True):
        return docker(
            "compose",
            "--env-file",
            str(self.vars),
            "--project-name",
            self.name,
            "--file",
            str(FILE),
            *args,
            timeout=timeout,
            check=check,
        )

    def build(self):
        for name in ("backend", "web"):
            docker(
                "build",
                "--pull=false",
                "--build-arg",
                f"INSTALL_ID={self.name}",
                "--label",
                f"aegisflow.install={self.name}",
                "--tag",
                f"aegisflow-{name}:{self.name}",
                "--file",
                str(ROOT / f"deploy/images/{name}.Dockerfile"),
                str(ROOT),
                timeout=900,
            )
        certify = f"aegisflow-certify:{self.name}"
        docker(
            "build",
            "--pull=false",
            "--build-arg",
            f"INSTALL_ID={self.name}",
            "--target",
            "certify",
            "--build-context",
            f"conformance={ROOT / 'backend/tests'}",
            "--label",
            f"aegisflow.install={self.name}",
            "--tag",
            certify,
            "--file",
            str(ROOT / "deploy/images/backend.Dockerfile"),
            str(ROOT),
            timeout=900,
        )
        image_id = docker("image", "inspect", "--format", "{{.Id}}", certify).strip()
        assert image_id.startswith("sha256:")
        self.vars.write_text(self.vars.read_text() + f"YUCREW_CERTIFY_IMAGE={image_id}\n")

    def inspect(self):
        identifiers = self.compose("ps", "--all", "--quiet").split()
        rows = json.loads(docker("inspect", *identifiers))
        return {row["Config"]["Labels"]["com.docker.compose.service"]: row for row in rows}

    def get(self, path):
        context = ssl.create_default_context()
        context.load_verify_locations(self.root / "caddy/caddy/pki/authorities/local/root.crt")
        raw = socket.create_connection(("127.0.0.1", self.console), 10)
        connection = http.client.HTTPSConnection(HOST, self.console, timeout=10)
        connection.sock = context.wrap_socket(raw, server_hostname=HOST)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    def remove(self):
        self.compose("down", "--timeout", "60", check=False)
        images = docker("image", "ls", "-q", "--filter", f"label=aegisflow.install={self.name}").split()
        for image in dict.fromkeys(images):
            docker("image", "rm", "-f", image, check=False)


@pytest.fixture(scope="module")
def home():
    root = Path(tempfile.mkdtemp(prefix="af-home-", dir="/tmp"))
    root.chmod(0o700)
    item = Home(root)
    try:
        item.build()
        item.compose("up", "--detach", "--wait", "--wait-timeout", "240")
        yield item
    finally:
        try:
            item.remove()
        finally:
            rmtree(root)


def listening():
    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    rows += [line.split() for line in Path("/proc/net/tcp6").read_text().splitlines()[1:]]
    result = {}
    for row in rows:
        if row[3] == "0A":
            address, port = row[1].split(":")
            result.setdefault(int(port, 16), set()).add(address)
    return result


def test_sign_in_page_and_api_answer_through_https(home):
    status, page = home.get("/login")
    assert status == 200 and "<html" in page
    status, body = home.get("/api/v1/session")
    assert status == 401 and json.loads(body)["code"] == "unauthorized"


def test_services_get_only_what_they_need(home):
    rows = home.inspect()
    assert set(rows) == SERVICES
    for name, row in rows.items():
        host, sources = row["HostConfig"], {mount["Source"] for mount in row["Mounts"]}
        assert host["ReadonlyRootfs"] and "ALL" in host["CapDrop"], name
        assert any(option.startswith("no-new-privileges") for option in host["SecurityOpt"]), name
        assert not host["Privileged"] and host["PidsLimit"] and host["Memory"], name
        assert row["Config"]["User"] not in ("", "0", "root"), name
        # Quyền Docker ngang quyền root của máy nên chỉ các dịch vụ cần thiết được giữ.
        assert ("/var/run/docker.sock" in sources) == (name in ("worker", "ops", "preview")), name
        assert (str(home.root / "secrets/key") in sources) == (name in ("worker", "timer", "preview")), name
        assert str(home.root) not in sources and str(home.root / "secrets") not in sources, name
        text = json.dumps(row)
        assert home.password not in text and home.key not in text, name
    assert {mount["Source"] for mount in rows["web"]["Mounts"]} == set()
    assert not next(m for m in rows["api"]["Mounts"] if m["Destination"].endswith("/data"))["RW"]
    assert rows["ops"]["Config"]["Env"] and any(
        value
        == "YUCREW_CERTIFY_IMAGE="
        + docker("image", "inspect", "--format", "{{.Id}}", f"aegisflow-certify:{home.name}").strip()
        for value in rows["ops"]["Config"]["Env"]
    )


def test_nothing_listens_outside_this_machine(home):
    ports = {int(line.partition("=")[2]) for line in home.vars.read_text().splitlines() if "_PORT=" in line}
    open_ports = listening()
    seen = ports & open_ports.keys()
    assert len(seen) >= 5  # preview chỉ chạy khi có model thật
    for port in seen:
        assert open_ports[port] == {"0100007F"}, port


def test_restart_keeps_the_database_and_stops_cleanly(home):
    query = "SELECT version_num FROM alembic_version"
    psql = ("exec", "-T", "db", "psql", "-U", "aegisflow", "-d", "aegisflow", "-Atc", query)
    before = home.compose(*psql)
    home.compose("stop", "--timeout", "60", "worker")
    assert home.inspect()["worker"]["State"]["ExitCode"] == 0
    home.compose("down", "--timeout", "60")
    assert home.compose("ps", "--all", "--quiet") == ""
    home.compose("up", "--detach", "--wait", "--wait-timeout", "240")
    assert home.compose(*psql) == before
    assert home.get("/login")[0] == 200
