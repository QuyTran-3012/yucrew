"""Đối chứng marker qua đúng cấu hình proxy đã giao."""

import http.client
import json
import socket
import ssl
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IMAGE = "caddy:2.10.2-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d"
CADDYFILE = Path(__file__).resolve().parents[3] / "deploy" / "Caddyfile"


def test_caddy_overwrites_client_marker_for_forwarded_request():
    class Echo(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.dumps(self.headers.get_all("X-YuCrew-Path", [])).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        console_port = port.getsockname()[1]
    name = "aegisflow-caddy-test-" + uuid.uuid4().hex
    command = [
        "docker",
        "run",
        "--detach",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--label",
        f"aegisflow.install={name}",
        "--network",
        "host",
        "--tmpfs",
        "/data",
        "--tmpfs",
        "/config",
        "--env",
        f"YUCREW_CONSOLE_PORT={console_port}",
        "--env",
        f"YUCREW_API_PORT={upstream.server_port}",
        "--volume",
        f"{CADDYFILE}:/etc/caddy/Caddyfile:ro",
        IMAGE,
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=30)
        context = ssl._create_unverified_context()

        def marker(headers):
            deadline = time.monotonic() + 20
            while True:
                connection = http.client.HTTPSConnection(
                    "console.yucrew.localhost", console_port, context=context
                )
                try:
                    connection.putrequest("POST", "/api/v1/session/local")
                    for key, value in headers:
                        connection.putheader(key, value)
                    connection.endheaders()
                    response = connection.getresponse()
                    assert response.status == 200
                    return json.loads(response.read())
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
                finally:
                    connection.close()

        assert marker([]) == ["direct"]
        for header in (
            "X-Forwarded-For",
            "X-Forwarded-Host",
            "X-Forwarded-Proto",
            "X-Forwarded-Port",
            "X-Real-IP",
            "Forwarded",
            "CF-Connecting-IP",
            "CF-Ray",
            "True-Client-IP",
        ):
            for value in ("present", ""):
                assert marker([(header, value)]) == ["forwarded"], header
                assert marker([(header, value), ("X-YuCrew-Path", "direct")]) == ["forwarded"], header
                assert marker(
                    [(header, value), ("X-YuCrew-Path", "direct"), ("X-YuCrew-Path", "direct")]
                ) == ["forwarded"], header
        assert marker([("X-YuCrew-Path", "forwarded")]) == ["direct"]
    finally:
        subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=30, check=False)
        upstream.shutdown()
        upstream.server_close()
        thread.join()
