import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_proxy_configuration_and_units():
    caddy = (ROOT / "deploy/Caddyfile").read_text()
    for item in (
        "admin off",
        "skip_install_trust",
        "auto_https disable_redirects",
        "bind 127.0.0.1",
        "tls internal",
        "flush_interval -1",
        "header_up -X-Forwarded-*",
        "header_up -Forwarded",
        "header_up -X-Real-IP",
    ):
        assert item in caddy
    proxy = (ROOT / "deploy/systemd/aegisflow-proxy.service").read_text()
    # Bỏ hết quyền thì kernel từ chối chạy file caddy của image.
    assert "--cap-drop ALL --cap-add NET_BIND_SERVICE" in proxy
    assert "@sha256:" in proxy
    for name in ("api", "worker", "web", "db", "proxy"):
        unit = (ROOT / f"deploy/systemd/aegisflow-{name}.service").read_text()
        if name != "db":
            # Worker tự thoát mã 0 để nhận cài đặt mới của chủ máy, nên phải luôn được mở lại.
            assert f"Restart={'always' if name == 'worker' else 'on-failure'}\n" in unit
        assert name == "proxy" or f"EnvironmentFile=/etc/aegisflow/{name}.env" in unit
        if name not in ("db", "proxy"):
            assert f"User=aegisflow-{name}" in unit
            assert "ProtectSystem=strict" in unit


def test_entrypoint_rejects_bad_settings_without_echo(tmp_path):
    sentinel = "invalid-" + "setting-value"
    env = os.environ.copy()
    env.update(YUCREW_DATABASE_URL=sentinel, YUCREW_DATA_DIR=str(tmp_path), YUCREW_BIND_HOST=sentinel)
    result = subprocess.run([sys.executable, "-m", "aegisflow.api"], env=env, capture_output=True, timeout=10)
    assert result.returncode == 1
    assert result.stderr.strip() == b"invalid_settings: YUCREW_BIND_HOST"


def test_old_schema_is_rejected_without_migration(restore_url, tmp_path):
    from sqlalchemy import create_engine, text

    engine = create_engine(restore_url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('old')"))
    env = os.environ.copy()
    env.update(YUCREW_DATABASE_URL=restore_url, YUCREW_DATA_DIR=str(tmp_path))
    result = subprocess.run([sys.executable, "-m", "aegisflow.api"], env=env, capture_output=True, timeout=15)
    assert result.returncode == 1
    assert result.stderr.strip() == b"schema_revision_mismatch"
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "old"
    engine.dispose()


def test_systemd_units_verify():
    if sys.platform != "linux":
        return
    units = sorted((ROOT / "deploy/systemd").glob("aegisflow-*.service"))
    assert len(units) == 7
    units += sorted((ROOT / "deploy/systemd").glob("aegisflow-*.timer"))
    result = subprocess.run(["systemd-analyze", "verify", *map(str, units)], capture_output=True, text=True)
    unexpected = [
        line
        for line in result.stderr.splitlines()
        if not ("not executable: No such file or directory" in line and "Command /opt/" in line)
        and "Failed to determine user credentials" not in line
        # verify cũng đọc unit của hệ điều hành; cảnh báo của chúng không phải của mình.
        and not line.startswith("/usr/lib/systemd/system/")
    ]
    assert not unexpected
    assert result.returncode == 0 or (result.stderr.strip() and not unexpected)


def test_published_ports_are_loopback():
    import re

    import yaml

    compose = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())
    for service in compose["services"].values():
        for port in service.get("ports", []):
            assert re.fullmatch(r"127\.0\.0\.1:\d+:\d+", port)
    caddy = (ROOT / "deploy/Caddyfile").read_text()
    sites = re.findall(r"^\S+:\{\$YUCREW_\w+_PORT:\d+\} \{\n\t(.*)$", caddy, re.M)
    assert sites == ["bind 127.0.0.1", "bind 127.0.0.1"]
    targets = re.findall(r"reverse_proxy\s+(\S+)", caddy)
    assert len(targets) == 3
    assert all(target.startswith("127.0.0.1:") for target in targets)
    web = (ROOT / "deploy/systemd/aegisflow-web.service").read_text()
    assert "next start -H 127.0.0.1 -p 3100" in web


def test_live_api_reads_artifact_and_stops_with_open_stream(
    database_url, tmp_path, owner, password, member_project, seed_gate, add_artifact
):
    import socket
    import time

    import httpx

    from aegisflow.api.blobs import BlobStore

    project = member_project("Deploy")
    gate = seed_gate(project)
    data = b"deployment artifact"
    digest = BlobStore(tmp_path).write(data)
    artifact = add_artifact(gate, "diff", None, blob_sha256=digest, sha256=digest, size_bytes=len(data))
    paths = [tmp_path, tmp_path / "sha256", tmp_path / "sha256" / digest[:2]]
    for path in paths:
        path.chmod(0o550)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update(YUCREW_DATABASE_URL=database_url, YUCREW_DATA_DIR=str(tmp_path), YUCREW_BIND_PORT=str(port))
    process = subprocess.Popen(
        [sys.executable, "-m", "aegisflow.api"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            timeout=2,
            headers={"Host": "console.yucrew.localhost:8443"},
        ) as client:
            deadline = time.monotonic() + 15
            while True:
                try:
                    if client.get("/healthz").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            login = client.post(
                "/api/v1/session",
                json={"password": password},
                headers={"Origin": "https://console.yucrew.localhost:8443"},
            )
            assert login.status_code == 200
            cookie = login.cookies.get("__Host-aegisflow")
            assert cookie
            headers = {"Cookie": f"__Host-aegisflow={cookie}"}
            download = client.get(f"/api/v1/projects/{project}/artifacts/{artifact}", headers=headers)
            assert download.status_code == 200 and download.content == data
            with client.stream("GET", f"/api/v1/projects/{project}/events", headers=headers) as stream:
                assert stream.status_code == 200
                start = time.monotonic()
                process.terminate()
                process.wait(timeout=5)
                assert time.monotonic() - start < 5
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for path in paths:
            path.chmod(0o750)


def test_database_unit_waits_for_tcp_health():
    import yaml

    compose = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())
    health = compose["services"]["db"]["healthcheck"]["test"]
    assert "pg_isready -h 127.0.0.1 -U aegisflow -d aegisflow" in " ".join(health)
    unit = (ROOT / "deploy/systemd/aegisflow-db.service").read_text()
    for item in (
        "Type=oneshot",
        "RemainAfterExit=yes",
        "up --detach --wait --wait-timeout 300 db",
        "TimeoutStartSec=600",
    ):
        assert item in unit
    assert "Restart=" not in unit
    for name in ("backup", "retention", "api", "worker"):
        unit = (ROOT / f"deploy/systemd/aegisflow-{name}.service").read_text()
        assert "After=aegisflow-db.service" in unit
        assert "Wants=aegisflow-db.service" in unit


def test_port_template_matches_proxy():
    template = (ROOT / "deploy/config/variables.example").read_text()
    for name in ("YUCREW_API_PORT", "YUCREW_WEB_PORT", "YUCREW_CONSOLE_PORT"):
        assert name not in template
    assert "proxy" in next(line for line in template.splitlines() if "YUCREW_BIND_PORT" in line)


def test_first_run_shell_blocks_parse_and_restore_stops_on_failure():
    import re

    doc = (ROOT / "docs/operations/first-run.md").read_text()
    blocks = re.findall(r"```bash\n(.*?)\n```", doc, re.S)
    assert blocks
    for block in blocks:
        result = subprocess.run(["bash", "-n"], input=block, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    restores = [block for block in blocks if "aegisflow.admin.cli restore " in block]
    assert len(restores) == 2
    assert all(block.startswith("(\nset -e\n") and block.rstrip().endswith(")") for block in restores)
    assert "test -s /tmp/aegisflow-root.crt" in doc
    assert "runuser -u aegisflow-api -- touch /var/lib/aegisflow/artifacts/x" in doc
